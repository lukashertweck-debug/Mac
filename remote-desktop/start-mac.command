#!/bin/bash
# Starts the remote desktop on a Mac. The first start installs what it needs.
set -e
cd "$(dirname "$0")"
if ! xcode-select -p >/dev/null 2>&1 && [ "$(command -v python3)" = /usr/bin/python3 ]; then
  echo "Python is missing. Install it from https://www.python.org/downloads/ and start this again."
  exit 1
fi
[ -x .venv/bin/python ] || python3 -m venv .venv
.venv/bin/python -m pip install --quiet --disable-pip-version-check -r requirements.txt
exec .venv/bin/python server.py "$@"
