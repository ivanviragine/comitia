# Contributing to Comitia

Use Python 3.11+ and [uv](https://docs.astral.sh/uv/). From the checkout:

```bash
uv sync --locked --extra dev
./scripts/check-all.sh
```

The default `./scripts/test.sh` uses up to four pytest workers. Pass a file
for a focused run or `tests/` to run the entire suite serially.

The tests use a stand-in for Crossby’s agent runtime. Use synthetic material
when reproducing a provider or host issue.

Open a [GitHub issue](https://github.com/ivanviragine/comitia/issues) for bugs,
questions, or feature requests. Include the installed Comitia version
(`comitia --version`), the host and participant CLI versions,
the approval mode, and a small reproduction. Report vulnerabilities through
the [private security reporting route](SECURITY.md).

## Test the installed browser

Use an empty output directory and an isolated environment. With Chrome installed, run these commands from the repository root.

```bash
work=$(mktemp -d)
./scripts/check-package.sh --out-dir "$work/dist"
uv venv "$work/browser"
uv pip install --python "$work/browser/bin/python" "$work"/dist/*.whl pytest playwright
"$work/browser/bin/python" -I -m pytest -o pythonpath= tests/browser_journeys.py
"$work/browser/bin/python" -I tests/browser_catalog.py
```

CI runs both suites on every code PR. The journeys exercise the installed package against scripted participants. The catalog check also reads installed tool metadata.

## Releases

Use Conventional Commit PR titles: `fix:` for a patch, `feat:` for a minor,
and `!` or a `BREAKING CHANGE:` footer for a major release. CI checks the title.

The [release guide](docs/releases.md) covers the shared release-PR process,
version policy, App setup, recovery and cost controls. Normal merges update one
pending release PR. Merge that reviewed PR after CI and review are clear to
approve shipping. Tagging, Trusted Publishing and public verification then run
automatically; verified PyPI publication precedes public GitHub release notes.

The registered publisher stays `release.yml` in the tag-only `pypi` environment.
The package gate clean-installs both distributions and checks their installed
metadata, module version and CLI help. `uvx twine check --strict` remains part
of publication. Use a new version to correct an uploaded distribution; release
tags remain protected from updates and deletion.
