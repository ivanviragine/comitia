# Contributing to Comitia

Use Python 3.11+ and [uv](https://docs.astral.sh/uv/). From the checkout:

```bash
uv sync --locked --extra dev
./scripts/check-all.sh
```

The tests use a stand-in for Crossby’s agent runtime. Use synthetic material
when reproducing a provider or host issue.

Open a [GitHub issue](https://github.com/ivanviragine/comitia/issues) for bugs,
questions, or feature requests. Include the installed Comitia version
(`uv tool list` for a tool install), the host and participant CLI versions,
the approval mode, and a small reproduction. Report vulnerabilities through
the [private security reporting route](SECURITY.md).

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
