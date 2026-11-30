#!/bin/sh
set -eu
cd "$(dirname "$0")"

python3 -c 'import platform, sys; sys.exit(not (sys.platform.startswith("linux") and platform.machine() == "x86_64" and (3, 10) <= sys.version_info[:2] <= (3, 14)))' || {
    echo "FlashDock requires x64 Linux and Python 3.10 through 3.14." >&2
    exit 1
}

if ! .venv-linux/bin/python -m pip --version >/dev/null 2>&1; then
    python3 -m venv .venv-linux || {
        echo "Could not create the Python environment. Install python3-venv, then rerun setup." >&2
        exit 1
    }
fi
.venv-linux/bin/python -m pip install -r requirements-linux.txt
echo "FlashDock is ready. Run: sh run-linux.sh"
