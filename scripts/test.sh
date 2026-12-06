#!/usr/bin/env bash
set -euo pipefail
uv run --frozen --no-sync pytest "${@:-tests/}"
