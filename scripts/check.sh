#!/usr/bin/env bash
set -euo pipefail
release_scripts=(scripts/release.py scripts/check_package.py scripts/ci_reuse.py)
uv run --frozen --no-sync ruff check src tests "${release_scripts[@]}"
uv run --frozen --no-sync mypy src "${release_scripts[@]}"
