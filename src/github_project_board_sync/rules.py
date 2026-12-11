"""Configuration and rules.

A rule is a mapping with an optional "when" (conditions, all must match) and
an action, e.g. "board" for intake rules. Rules are evaluated in order and
the first match wins; a rule without "when" matches everything.

Each condition key is a function in CONDITIONS that gets the item and the
configured value. To support a new kind of condition, add one there.
"""

from dataclasses import dataclass, field
from pathlib import Path

import yaml


class ConfigError(Exception):
    pass


def as_list(value):
    return value if isinstance(value, list) else [value]


CONDITIONS = {
    # login of the author, or a list of logins
    "author": lambda item, value: item.author in as_list(value),
    # "issue" or "pr"
    "type": lambda item, value: item.kind in as_list(value),
    # the item carries at least one of these labels
    "label": lambda item, value: bool(set(as_list(value)) & set(item.labels)),
    # repository name, or a list of names
    "repo": lambda item, value: item.repo in as_list(value),
}


@dataclass
class Config:
    org: str
    boards: dict  # name -> project number
    intake: list
    exclude_repos: set = field(default_factory=set)


def check_rules(rules, section, action, choices):
    if not isinstance(rules, list) or not rules:
        raise ConfigError(f"'{section}' must be a non-empty list of rules")
    for number, rule in enumerate(rules, 1):
        where = f"{section} rule {number}"
        if not isinstance(rule, dict):
            raise ConfigError(f"{where}: must be a mapping")
        when = rule.get("when", {})
        if not isinstance(when, dict):
            raise ConfigError(f"{where}: 'when' must be a mapping")
        unknown = set(when) - set(CONDITIONS)
        if unknown:
            raise ConfigError(
                f"{where}: unknown condition(s) {sorted(unknown)}, "
                f"known: {sorted(CONDITIONS)}"
            )
        if rule.get(action) not in choices:
            raise ConfigError(f"{where}: '{action}' must be one of {sorted(choices)}")


def parse_config(data):
    if not isinstance(data, dict):
        raise ConfigError("must be a mapping")
    if not isinstance(data.get("org"), str):
        raise ConfigError("'org' must be the organization's login")
    boards = data.get("boards")
    if not isinstance(boards, dict) or not boards:
        raise ConfigError("'boards' must map board names to project numbers")
    if not all(isinstance(number, int) for number in boards.values()):
        raise ConfigError("'boards': project numbers must be integers")
    check_rules(data.get("intake"), "intake", "board", boards)
    exclude_repos = data.get("exclude_repos") or []
    if not isinstance(exclude_repos, list) or not all(
        isinstance(repo, str) for repo in exclude_repos
    ):
        raise ConfigError("'exclude_repos' must be a list of repository names")
    return Config(
        org=data["org"],
        boards=boards,
        intake=data["intake"],
        exclude_repos=set(exclude_repos),
    )


def load_config(path):
    try:
        return parse_config(yaml.safe_load(Path(path).read_text()))
    except yaml.YAMLError as error:
        raise ConfigError(f"{path}: {error}") from error
    except ConfigError as error:
        raise ConfigError(f"{path}: {error}") from error


def first_match(rules, item):
    for rule in rules:
        conditions = rule.get("when", {})
        if all(CONDITIONS[key](item, value) for key, value in conditions.items()):
            return rule
    return None
