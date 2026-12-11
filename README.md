# github-project-board-sync

Keeps the OSISM project boards in sync with the issues and pull requests of
the organization: every new issue and PR in a public OSISM repository is added
to the [Human Board](https://github.com/orgs/osism/projects/20) or, for
Renovate PRs, to the [Bot Board](https://github.com/orgs/osism/projects/21).

It replaces the `add-to-project` workflows in the individual repositories,
which ran on `pull_request_target`. GitHub blocks that trigger in public
repositories by default since 2026-12-02.

## How it works

The workflow `.github/workflows/sync.yml` runs every 15 minutes. Each run
looks at the issues and PRs created in the last two hours and adds those that
are not on their board yet, so a delayed or skipped run is made up for by the
next one. Adding is idempotent; nothing is ever added twice.

Which board an item goes to, and which repositories are skipped, is configured
in `config.yml`. Intake rules are evaluated in order and the first match wins.
Conditions: `author`, `type` (`issue`/`pr`), `label` and `repo`, each with a
single value or a list. New kinds of conditions are functions in
`CONDITIONS` in `src/github_project_board_sync/rules.py`.

The token is the organization secret `ADD_TO_PROJECT_PAT`; it needs the
`project` scope.

## Backfill and testing

Run the workflow manually (Actions → "Sync project boards" → Run workflow)
with:

- `since`: add everything created since this time, e.g. `2026-12-02`
- `dry-run`: only list what would be added

Items are added one per second or so (GitHub asks for a pause between
requests that change content), so a run adds at most about 600 items before
the job's 15-minute timeout. If a backfill stops early, for that or any other
reason, run it again with the same `since`: items already on their board are
skipped. Network errors, server errors and rate limits are retried
automatically.

Locally, with a token that has the `read:project` scope:

```sh
GH_TOKEN=$(gh auth token) uv run github-project-board-sync --since 2026-12-02 --dry-run
```

## Development

```sh
uv run ruff check
uv run ruff format
uv run pytest
```

## Keep this repository active

GitHub disables scheduled workflows in public repositories after 60 days
without commits. Renovate's weekly lockfile maintenance keeps the repository
active; if the schedule is disabled anyway, re-enable it under Actions.

## License

Apache License 2.0, see `LICENSE`.
