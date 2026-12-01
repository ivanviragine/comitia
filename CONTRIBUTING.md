# Contributing to Comitia

Use Python 3.11+ and [uv](https://docs.astral.sh/uv/). From the checkout:

```bash
uv sync --locked --extra dev
uv run --no-sync pytest
uv run --no-sync ruff check src tests
uv run --no-sync mypy src
```

The tests use a stand-in for Crossby’s agent runtime. Use synthetic material
when reproducing a provider or host issue.

Open a [GitHub issue](https://github.com/ivanviragine/comitia/issues) for bugs,
questions, or feature requests. Include the installed Comitia version
(`uv tool list` for a tool install), the host and participant CLI versions,
the approval mode, and a small reproduction. Report vulnerabilities through
the [private security reporting route](SECURITY.md).

## Releases

Merge a reviewed PR with the intended version in `pyproject.toml`,
`src/comitia/__init__.py`, and `uv.lock`. Verify CI, then create and push one
annotated `vX.Y.Z` tag at the merged commit. Publish a GitHub release with
compatibility and upgrade notes for that tag. Its workflow checks the tag,
builds the distributions, and uploads them through the tag-only `pypi`
environment with Trusted Publishing.

Check the PyPI version and install it in a fresh tool environment. If
publishing fails, check the registry before retrying that release job. Use
a new version to correct an uploaded distribution. Release tags are
protected from updates and deletion.
