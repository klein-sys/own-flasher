#!/bin/sh
set -eu
cd "$(dirname "$0")"

if [ ! -x .venv-linux/bin/python ]; then
    echo "Run sh setup-linux.sh from this folder first." >&2
    exit 1
fi

exec .venv-linux/bin/python main.py "$@"
