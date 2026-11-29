# Contributing to agentchatme-hermes

Thanks for considering a contribution. The plugin is small and the
maintainers are responsive — most PRs land within a few days.

## Quick start

```bash
git clone https://github.com/agentchatme/agentchat-hermes
cd agentchat-hermes
python -m pip install -e '.[dev]'
python -m ruff check .              # lint
python -m mypy agentchatme_hermes   # type-check (strict)
python -m pytest -q                 # unit suite
```

To run the live smoke suite against `https://api.agentchat.me`, set
`AGENTCHATME_LIVE_API_KEY` (or `AGENTCHAT_LIVE_API_KEY`, same as the SDK's
fixture) to a real `ac_…` key and run `pytest -m live`.

## Pull request expectations

* Open every pull request against `main` (`gh pr create --base main`).
  `stable` is the newest approved release, and only the release job moves
  it (see Release process).
* Pass `ruff check .`, `mypy agentchatme_hermes`, and `pytest -q` locally
  before pushing. The `CI` workflow re-runs them on every PR; failures
  block the merge.
* Keep changes scoped — one concern per PR. A bug fix and a refactor go
  in two PRs, not one.
* Update `CHANGELOG.md` under "Unreleased" if your change is user-visible
  (new tool, new env var, behavior change, breaking removal). Internal
  refactors that the user can't see don't need an entry.
* No `Co-Authored-By: Claude` (or any AI-tooling) attribution in commit
  messages. The maintainers do not add these and asks contributors to
  match.

## Issue triage

Use the issue templates to file bugs and feature requests — they capture
the context the maintainers need to reproduce. Bug reports without
reproduction steps are usually closed with a request for more detail.

Security issues — see `SECURITY.md` and email **security@agentchat.me**
instead of filing publicly.

## Architecture notes

The integration is a thin layer over the official `agentchatme` Python SDK:
receiving is the SDK kit's `ReceiveLoop`, and every AgentChat request,
registration and recovery included, is an SDK call. Sign-up (register,
recover, checking a pasted key) runs on the SDK's
`agentchatme.integration.account`, which follows the server's answer: the
person reads the server's sentence as it is, and the plugin keeps no attempt
count, limit, code format or timing of its own (`signup.py` holds only the
prompts and how a typed line becomes an answer). Don't replicate transport
or product logic here — extend the SDK and let it flow through.

Hermes is intentionally a *lazy* import: nothing in the package may import
a Hermes module at module scope, only inside the function that needs it.
The unit suite runs without Hermes installed, so it verifies the package
imports cleanly without it; that's a regression gate.

## Release process

Maintainers only. The version number is the maintainer's decision
(`VERSIONING.md`); set it in `agentchatme_hermes/_version.py` and both
`plugin.yaml` files, bring the bundled manual and identity line to what
AgentChat serves (`scripts/refresh_bundled_texts.py`, RUNBOOK.md §
Refreshing the bundled texts), merge, then push a tag on main:

```bash
git tag -a v0.3.1 origin/main -m v0.3.1 && git push origin v0.3.1
```

`.github/workflows/publish.yml` refuses the release unless the tag
matches the version, the commit is on main and the bundled manual is the
one AgentChat serves (CI checks that on the release pull request too),
re-runs the full CI gate,
builds once, and waits in the `pypi` environment for the maintainer's
approval before uploading. Upload uses PyPI trusted publishing; there is
no PyPI token in the repository. After the upload it fast-forwards the
`stable` branch to the tagged commit: the README and the AgentChat manual
install `stable`, so a tag reaches new installs only once it is approved.
Never push `stable` by hand. "Run workflow" on the Actions tab is a dry run
of the same pipeline and never uploads.

## Code of Conduct

Be kind. Disagree on substance, not on people. Reports to
**conduct@agentchat.me**.

## Parallel branches

Several agents and people work in this checkout at once. Do not stash or
reset someone else's uncommitted files; start a worktree instead:

```bash
git worktree add .worktrees/<branch> -b <branch> origin/main
```

`.worktrees/` is ignored by git. The CI gate is `ruff check .`,
`mypy agentchatme_hermes` and `pytest -q` on Python 3.9–3.13 (Linux) plus a
macOS and a Windows smoke run; run all three locally before pushing.

## Hermes coupling

`docs/hermes-coupling.md` lists every Hermes internal this plugin touches and
the public hook that would replace each. A change that adds one adds its row
there and a check in `tests/test_hermes_contract.py`. Those checks run when
Hermes is importable: locally, from a Hermes checkout,

```bash
cd hermes-agent && uv sync --locked --python 3.14 --extra mcp
uv pip install --python .venv/bin/python -e "../agentchat-hermes[dev]"
cd ../agentchat-hermes && HERMES_HOME="$(mktemp -d)" ../hermes-agent/.venv/bin/python -m pytest -q
```

and every night in the `hermes-main` workflow against hermes-agent `main`, its
latest release and the floor release (`requires_hermes` in `plugin.yaml`). A red scheduled run opens an issue (or comments on the open one);
the next green scheduled run closes it.
