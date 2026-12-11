import pytest

from github_project_board_sync.github import Item
from github_project_board_sync.rules import (
    ConfigError,
    first_match,
    load_config,
    parse_config,
)


def item(**overrides):
    values = dict(
        node_id="I_1",
        url="https://github.com/osism/repo/issues/1",
        kind="issue",
        repo="repo",
        author="someone",
        labels=[],
        boards=set(),
    )
    values.update(overrides)
    return Item(**values)


CONFIG = {
    "org": "osism",
    "boards": {"human": 20, "bots": 21},
    "intake": [
        {"when": {"author": "renovate"}, "board": "bots"},
        {"board": "human"},
    ],
}


def test_first_matching_rule_wins():
    config = parse_config(CONFIG)
    assert first_match(config.intake, item(author="renovate"))["board"] == "bots"
    assert first_match(config.intake, item(author="someone"))["board"] == "human"


@pytest.mark.parametrize(
    "when, matches",
    [
        ({"type": "pr"}, True),
        ({"type": ["issue"]}, False),
        ({"label": "renovate"}, True),
        ({"label": ["other", "renovate"]}, True),
        ({"label": "other"}, False),
        ({"repo": ["repo", "x"]}, True),
        ({"type": "pr", "repo": "x"}, False),  # all conditions must match
        ({}, True),
    ],
)
def test_conditions(when, matches):
    rules = [{"when": when, "board": "bots"}]
    pr = item(kind="pr", labels=["renovate"])
    assert (first_match(rules, pr) is not None) is matches


def test_no_match():
    rules = [{"when": {"author": "renovate"}, "board": "bots"}]
    assert first_match(rules, item()) is None


@pytest.mark.parametrize(
    "change, message",
    [
        ({"intake": []}, "non-empty list"),
        ({"intake": [{"board": "nowhere"}]}, "must be one of"),
        ({"intake": [{"when": {"colour": "red"}, "board": "human"}]}, "colour"),
        ({"boards": {"human": "20"}}, "integers"),
        ({"org": None}, "'org'"),
        # a single name instead of a list would exclude nothing
        ({"exclude_repos": "config-manager"}, "list of repository names"),
        ({"exclude_repos": [1, 2]}, "list of repository names"),
    ],
)
def test_invalid_config(change, message):
    with pytest.raises(ConfigError, match=message):
        parse_config({**CONFIG, **change})


def test_exclude_repos():
    assert parse_config(CONFIG).exclude_repos == set()
    config = parse_config({**CONFIG, "exclude_repos": ["a", "b"]})
    assert config.exclude_repos == {"a", "b"}


def test_yaml_syntax_error_is_a_config_error(tmp_path):
    path = tmp_path / "config.yml"
    path.write_text("org: osism\nboards: {human: 20\n")
    with pytest.raises(ConfigError, match="config.yml"):
        load_config(path)


def test_empty_file_is_a_config_error(tmp_path):
    path = tmp_path / "config.yml"
    path.write_text("")
    with pytest.raises(ConfigError, match="must be a mapping"):
        load_config(path)
