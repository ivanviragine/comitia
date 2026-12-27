# Releases

Crossby, Comitia, WADE and Magoo use the same release-PR process. Each package
keeps its own version, compatibility requirements and package checks.

## Approving a release

The `comitia-v2` branch builds an unpublished 2.0.0 package. Merges to this
branch run CI only. Release preparation runs on `main`. The
[GitHub releases](https://github.com/ivanviragine/comitia/releases) list shows
published versions. See [the 2.0.0 transition](#the-200-transition) below.

Normal PR merges update one pending release PR. They do not independently bump
the version on `main` or publish a package. Release Please collects unreleased
Conventional Commits and updates `pyproject.toml`, the package `__version__`,
`uv.lock`, its release manifest and `CHANGELOG.md` together.

Review that PR and its changelog, wait for CI and review findings to be clear,
then merge it. This is the approval to ship. The remaining steps are automatic:

1. `Prepare Release` tags the reviewed merge commit and creates draft notes.
2. The tag starts `Publish to PyPI`, using the repository's registered publisher
   workflow (`release.yml` for Comitia).
3. The build job checks matching source versions, changelog, tag identity and
   ancestry on `main`, then runs the quality gate. Automatically prepared drafts
   target the full reviewed commit SHA; manually created drafts naming only a
   moving branch are rejected. The job builds a wheel and source
   archive once, checks their contents and clean-installs both.
4. A separate upload job publishes those exact files with PyPI Trusted
   Publishing. Only this job receives OIDC publishing permission.
5. A verification job checks the public artifact hashes and clean-installs the
   public package. Only after it passes are the draft GitHub notes published.

No terminal release command or second **Publish Release** click is needed for
the normal path. The release PR can be reviewed and merged by a maintainer or
an authorized agent. The automation never enables auto-merge itself.

Comitia's release quality gate and clean installations use Python 3.11, its
minimum supported version. PR CI tests both Python 3.11 and 3.14.

## Versions and compatibility

- `fix:` produces a patch release; `feat:` produces a minor release.
- A `!` or `BREAKING CHANGE:` footer produces a major release, including for
  packages below 1.0. The same policy applies across the four repositories.
- Documentation, tests and maintenance changes can accumulate until the next
  release-worthy change. Use a `fix:` commit for a maintenance correction that
  needs a package release; an override alone does not make hidden changelog
  entries release-worthy.
- Crossby consumers keep independent version ranges. A new Crossby API can
  require a dependency-update PR in its consumers; it does not force identical
  package versions or simultaneous releases.

To refresh the pending release PR or deliberately choose a new stable version:

```bash
gh workflow run auto-version.yml --ref main
gh workflow run auto-version.yml --ref main -f release_as=X.Y.Z
```

Use a real `MAJOR.MINOR.PATCH` value above the published version. Review the
resulting release PR. The override chooses the version for that refresh; if
another merge refreshes the PR, request the override again before merging the
release. Do not edit the manifest as an ordinary version-bump
shortcut. Keep the explicit package and lockfile updaters in
`release-please-config.json`: `release-contract` exercises the actual engine
bundled in the pinned action and verifies that dependency resolutions survive
the update. The explicit override uses the matching CLI because the pinned
action does not forward that input in manifest mode. The contract also exercises
this CLI path. Update both engine pins alongside any release-action upgrade.

## The 2.0.0 transition

The wheel and CLI already report 2.0.0. Until the release PR, the manifest and
changelog retain the published 0.8.0 baseline. This prevents Release Please
from treating 2.0.0 as an existing release and proposing 3.0.0.

1. Use a release-worthy conventional commit such as `feat!: introduce Comitia v2`
   for the future integration squash. The preparation workflow selects the
   pinned CLI with `--release-as 2.0.0` while the package is at 2.0.0 and the
   manifest is at 0.8.0. No special commit footer is required.
2. Check the release PR for one 2.0.0 section comparing `v0.8.0...v2.0.0`.
   Include the migration notes below in that section when reviewing the release.
   The manifest must advance to 2.0.0. Tagged builds always require matching
   package, lockfile, module, manifest and changelog.
3. Once the release PR merges, the versions match and the standard action
   resumes automatically. Verify the draft and tag point at the reviewed merge
   before treating the release as published.

### Migration notes for 2.0.0

#### Breaking changes

* Replace 0.x recipe formats, standalone panels and journal imports with named participants, an exchange and explicit outputs. Move `panels:` out of `.comitia.yml` before setup. Keep the old environment for reading historical runs and journals. See [Upgrading from 0.x](../README.md#upgrading-from-0x).
* Choose a lead explicitly for consultations and panels. Only a lead with `authority: decide` can issue a binding decision. A single optional synthesizer writes the requested sections together.

#### Features

* Run independent reviews, consultations, panels, discussions, debates, critiques and Delphi estimates with human or AI participants. The CLI, Python API and browser share the same checked plan.
* Chair a panel in the local browser, direct questions with mentions, inspect evidence and build recipes with a form or YAML.
* Resume interrupted runs, recheck findings against revised material and produce new outputs from permitted evidence in a sealed exchange.
* Inspect provider access, session limits and shared quota before approval. Use `comitia --version` to check the installed version and `comitia setup --skill-only` to install the discussion skill while preserving local edits.

## One-time GitHub App configuration

Use a dedicated GitHub App installed only on the repositories it manages. It
needs repository **Contents**, **Issues** and **Pull requests** read/write, with
the default Metadata read access. It needs no webhook server, Actions write
permission or branch-protection bypass. Its token creates release PRs and tags;
ordinary required CI and review checks still apply to the merge.

Configure these Actions secrets separately in each repository:

- `RELEASE_APP_ID`: the numeric App ID.
- `RELEASE_APP_PRIVATE_KEY`: the downloaded private key, stored as an encrypted
  Actions secret. Do not commit it or paste it into issue/PR discussions.

For example, after selecting the intended repository and a local key file:

```bash
gh secret set RELEASE_APP_ID --repo OWNER/REPO --body "$release_app_id"
gh secret set RELEASE_APP_PRIVATE_KEY --repo OWNER/REPO < "$release_key_path"
```

The App token lets its PRs and tag pushes start workflows automatically.
`GITHUB_TOKEN` does not trigger ordinary downstream push workflows. Avoid
`pull_request_target`; GitHub's default policy blocks it in public repos.
See [workflow triggers](https://docs.github.com/en/actions/how-tos/write-workflows/choose-when-workflows-run/trigger-a-workflow)
and [the default event policy](https://docs.github.com/en/actions/reference/security/securely-using-pull_request_target).

Keep PyPI's Trusted Publisher bound to the existing repository, publisher
filename and `pypi` environment. Renaming a workflow without updating that
registration breaks OIDC. The environment permits version-tag refs. Published
version tags must remain protected from updates and deletion.

## Cost controls

The four public repositories use standard Ubuntu runners. No larger runner,
paid GitHub plan or hosted release service is required. Release preparation
keeps one pending refresh, superseded PR CI is canceled, distribution artifacts
are retained for one day, and publishing does not retain dependency caches.
Keep paid runner and Copilot AI-review usage separate from this automation.

## Recovery

For a workflow outage or upload failure, inspect the failed step and rerun the
failed jobs for the same tag. The GitHub release remains a draft until public
verification succeeds. After a successful PyPI upload, rerunning the final
notes job does not rebuild or upload the package.

Verification allows up to five minutes of backoff for each of PyPI's metadata
and package-index checks to catch up. The public install refreshes its index without
parsing resolver error messages. Persistent install failures, incorrect hashes
and failing CLI checks still stop the release.

To restart publishing explicitly, dispatch the workflow **at the tag**, rather
than at `main` with only a tag input:

```bash
gh workflow run release.yml --ref vX.Y.Z -f tag=vX.Y.Z
```

This preserves the tag-only environment and OIDC identity. Source and tag
versions must agree, and the tag must identify a reviewed commit on `main`.
Existing PyPI files must have the expected hashes. A partial upload can resume;
different bytes for an existing filename stop the workflow. If one-day build
artifacts have expired, rerun the build and check the comparison before
continuing. Do not bypass a hash conflict or replace an uploaded distribution.

If App authentication fails, check its installation, approved permissions and
the two repository secrets, then refresh `Prepare Release`. If only GitHub
notes failed after a verified upload, rerun that job. Fix a materially wrong
published package with a new release version. Never force-push a published tag.

## Initial baseline

The initial manifest is bootstrapped from the last published version. Existing
changelog history and published tags remain intact.
