#!/usr/bin/env bash
set -euo pipefail
uv run --frozen --no-sync ruff check src tests scripts/release.py scripts/check_package.py
uv run --frozen --no-sync mypy src scripts/release.py scripts/check_package.py
