#!/usr/bin/env bash
set -euo pipefail
# Keep individual files and explicit pytest arguments serial.
if [[ $# == 0 ]]; then
    set -- -n auto --maxprocesses=4 --dist=worksteal tests/
fi

exec uv run --frozen --no-sync pytest "${@:-tests/}"
