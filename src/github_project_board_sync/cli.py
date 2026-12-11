"""Add new issues and pull requests of an organization to its project boards.

Each run:

1. collects all issues and PRs created in the public, non-archived
   repositories of the organization since --since (default: the last 2 hours),
2. decides per item which board it belongs on, using the intake rules of the
   configuration (first matching rule wins),
3. adds the items that are not on their board yet.

Adding is idempotent, so overlapping time windows between runs are harmless:
they make up for delayed or skipped scheduled runs.

The token (GH_TOKEN or GITHUB_TOKEN) needs the "project" scope and read access
to the repositories; for --dry-run, "read:project" is enough.
"""

import argparse
import datetime as dt
import os
import sys
from dataclasses import dataclass, field

from .github import GitHub, GitHubError, add_to_board, get_board, iso, search_items
from .rules import ConfigError, first_match, load_config

DEFAULT_LOOKBACK = dt.timedelta(hours=2)


@dataclass
class Result:
    found: int = 0
    excluded: int = 0
    present: int = 0
    added: dict = field(default_factory=dict)  # board name -> [Item]
    unmatched: list = field(default_factory=list)
    failed: list = field(default_factory=list)  # [(Item, Board, error)]


def sync(github, config, boards, items, dry_run=False, log=print):
    """Add the items to their boards; returns what was done."""
    result = Result(found=len(items), added={name: [] for name in boards})
    for item in sorted(items, key=lambda item: item.url):
        if item.repo in config.exclude_repos:
            result.excluded += 1
            continue
        rule = first_match(config.intake, item)
        if rule is None:
            result.unmatched.append(item)
            continue
        board = boards[rule["board"]]
        if board.number in item.boards:
            result.present += 1
            continue
        if dry_run:
            log(f"would add {item.url} -> {board.title}")
        else:
            try:
                add_to_board(github, board, item)
            except GitHubError as error:
                log(f"FAILED {item.url} -> {board.title}: {error}")
                result.failed.append((item, board, error))
                continue
            log(f"added {item.url} -> {board.title}")
        result.added[board.name].append(item)
    return result


def report(result, boards, since, dry_run):
    verb = "Would add" if dry_run else "Added"
    lines = [
        f"### Project boards ({'dry run, ' if dry_run else ''}"
        f"created since {iso(since)})",
        "",
        f"- Found: {result.found} issues and PRs",
        f"- In excluded repositories: {result.excluded}",
        f"- Already on their board: {result.present}",
    ]
    for name, board in boards.items():
        lines.append(f"- {verb} to {board.title}: {len(result.added[name])}")
    if result.unmatched:
        lines.append(f"- Matched no intake rule: {len(result.unmatched)}")
        lines += [f"  - {item.url}" for item in result.unmatched]
    if result.failed:
        lines.append(f"- Failed: {len(result.failed)}")
        lines += [f"  - {item.url}: {error}" for item, _, error in result.failed]
    return "\n".join(lines)


def parse_since(value):
    try:
        timestamp = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as error:
        raise argparse.ArgumentTypeError(str(error)) from error
    if timestamp.tzinfo is None:
        timestamp = timestamp.replace(tzinfo=dt.UTC)
    return timestamp.astimezone(dt.UTC)


def main(argv=None):
    parser = argparse.ArgumentParser(
        prog="github-project-board-sync",
        description=__doc__.split("\n\n")[0],
    )
    parser.add_argument("--config", default="config.yml", help="default: %(default)s")
    parser.add_argument(
        "--since",
        type=parse_since,
        help="only items created at or after this ISO 8601 time "
        "(default: the last 2 hours)",
    )
    parser.add_argument(
        "--dry-run", action="store_true", help="only show what would change"
    )
    args = parser.parse_args(argv)

    token = os.environ.get("GH_TOKEN") or os.environ.get("GITHUB_TOKEN")
    if not token:
        parser.error("GH_TOKEN or GITHUB_TOKEN must be set")

    try:
        config = load_config(args.config)
    except (ConfigError, OSError) as error:
        sys.exit(f"Invalid configuration: {error}")

    github = GitHub(token)
    now = dt.datetime.now(dt.UTC).replace(microsecond=0)
    since = args.since or now - DEFAULT_LOOKBACK

    try:
        boards = {
            name: get_board(github, config.org, name, number)
            for name, number in config.boards.items()
        }
        items = search_items(github, config.org, since, now + dt.timedelta(seconds=1))
    except GitHubError as error:
        sys.exit(f"GitHub API error: {error}")

    result = sync(github, config, boards, items, dry_run=args.dry_run)

    text = report(result, boards, since, args.dry_run)
    print(text)
    if os.environ.get("GITHUB_STEP_SUMMARY"):
        with open(os.environ["GITHUB_STEP_SUMMARY"], "a") as handle:
            handle.write(text + "\n")

    return 1 if result.failed else 0


if __name__ == "__main__":
    sys.exit(main())
