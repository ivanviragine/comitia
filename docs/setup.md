# Set up Comitia

Comitia requires **Python 3.11+**. [uv](https://docs.astral.sh/uv/) installs the
[Crossby](https://github.com/ivanviragine/crossby) library with Comitia. Install
the coding tools your recipe calls separately.

For a single AI agent, [Codex CLI](https://github.com/openai/codex#installing-and-running-codex-cli)
and [Claude Code](https://code.claude.com/docs/en/quickstart) are two options.
Use an account with access to the model you choose.

[Install with an assistant](https://github.com/ivanviragine/crossby/blob/main/docs/install.md#install-with-an-assistant) · [AI CLI downloads and sign-in commands](https://github.com/ivanviragine/crossby/blob/main/docs/install.md#choose-an-ai-cli)

If you already use 0.x,
[back up your projects and migrate your settings](upgrading.md) before
running `uv tool upgrade comitia`. For a source install, run `uv tool install .`
in the checkout. To keep an existing tool installation, use
`uv sync --locked --extra dev` there and activate the environment with
`source .venv/bin/activate` (PowerShell `.venv\Scripts\Activate.ps1`).

## Check this machine

Setup checks are available from Comitia 2.8.0 with Crossby 0.99.0. Follow the
[Crossby suite instructions](https://github.com/ivanviragine/crossby#set-up-all-four-tools)
to install all four tools together. Comitia uses the Crossby library in its
own Python environment. Upgrading a separate `crossby` command leaves that
library unchanged.

From the project folder, run either check without installing skills.

```sh
comitia setup --check
comitia setup --check --accounts
```

The first checks local CLI versions, platform support, Git and GitHub CLI.
The second also queries supported account services and GitHub for sign-in
signals. Neither starts a model. OpenCode needs a manual provider check.
Review each feature in the report. A successful check can still list blocked
features. The browser offers the local check under **Setup → Check prerequisites**. Expand
**AI command versions and downloads** for official installer links.

Routine setup checks for executables on `PATH`. The explicit check also
runs `--version` on AI clients, which can initialize their local caches.

To set up all four projects together in a coordinated installation, preview
with `crossby setup --suite --tool codex --check`. Replace `--check` with
`--yes` to install project skills. Add `--register-wade` to request WADE
personal registration separately. You can still run Comitia without skills.

## Choose a recipe you can run

You can list recipes, edit them in `comitia ui` and read saved reports without
an AI login. For an AI run, make **every selected tool** available on the
launcher's `PATH`. Sign in or configure provider credentials in each CLI and
check access to the chosen model. A desktop login alone may leave the CLI
signed out. Each call uses that tool's account and may incur charges.

| Built-in recipes | Required CLIs |
| --- | --- |
| `plan-codex` | Codex (`codex`) |
| `plan-antigravity` | Antigravity CLI (`agy`) |
| `second-opinion`, `message-test`, `plan-claude` | Claude Code (`claude`). `message-test` also needs [two persona folders](recipes.md#choose-a-built-in-recipe). |
| `discussion`, `brief`, `human-council` | `claude` and `codex`. The council has a human chair and two AI participants. |
| `prd-review`, `deep-review` | `claude` and `agy` |
| `pr-review`, `pr-review-light`, `decision-debate` | `claude`, `codex` and `agy` |

Run `comitia recipe list --details` to see missing tools. With Claude Code,
preview a question from your project folder.

```sh
comitia check second-opinion --goal "What assumption should we test first?"
```

`check` verifies the plan and [tool restrictions](running.md#access-and-providers)
without asking a model. A passing check cannot confirm login, model entitlement
or remaining quota. Review the plan before using the printed run command.
**By default, `run` starts immediately**, including with a legacy
`approval: host` setting. Set `approval: strict` in `.comitia.yml` for
confirmation in a terminal or on the page.

For a plan document, try `comitia check plan-codex --material PLAN.md` or
substitute `plan-claude` or `plan-antigravity`. For managed code review with
challenge rounds, see [Magoo](https://github.com/ivanviragine/magoo-pr).

**No AI account yet?** Save this as `recipes/human.yml` in a new project folder.

```yml
participants:
  reader: {human: true}
exchange: {type: independent}
outputs:
  answer: {type: responses, source: participants}
```

Run `comitia check human --goal "What should we test?"`. The plan should show
zero model sessions. The printed command starts a run that waits for your
[human reply](running.md#run-a-recipe-and-follow-through).

## Optional tools and storage

- Run history needs a writable `~/.comitia` or `COMITIA_HOME`. Use the same
  project folder and store when switching between the CLI, skill and browser.
- A goal or local file can be used outside Git. For `--diff`, use Git in a
  checkout with a nonempty range. For `--pr`, install [GitHub CLI](https://cli.github.com/),
  check `gh auth status` and select a repository you can read. Posting a review
  requires additional permission. Check out the PR head if agents will read
  other files in the checkout.
- For the Python API, install `comitia` in the interpreter's environment.
  `uv tool install` keeps the command in a separate environment.

## Platform support

The browser runs on macOS and Linux. Ubuntu CI covers Python 3.11
and 3.14 and includes browser tests. Native Windows CI checks Python 3.14
startup, records, locking, workers, shell commands and recipe file operations.
Full Windows browser journeys, WSL and live provider access are unverified.
