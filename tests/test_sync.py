import datetime as dt

from github_project_board_sync import github as gh
from github_project_board_sync.cli import sync
from github_project_board_sync.github import Board, GitHubError, Item, search_items
from github_project_board_sync.rules import parse_config

UTC = dt.UTC

CONFIG = parse_config(
    {
        "org": "osism",
        "boards": {"human": 20, "bots": 21},
        "exclude_repos": ["skipped"],
        "intake": [
            {"when": {"author": "renovate"}, "board": "bots"},
            {"board": "human"},
        ],
    }
)
BOARDS = {
    "human": Board("human", 20, "P_20", "Human Board"),
    "bots": Board("bots", 21, "P_21", "Bot Board"),
}


def item(number, author="someone", repo="repo", boards=()):
    return Item(
        node_id=f"PR_{number}",
        url=f"https://github.com/osism/{repo}/pull/{number}",
        kind="pr",
        repo=repo,
        author=author,
        labels=[],
        boards=set(boards),
    )


class FakeGitHub:
    def __init__(self, fail=()):
        self.added = []
        self.fail = set(fail)

    def mutate(self, document, project, content):
        if content in self.fail:
            raise GitHubError("boom")
        self.added.append((project, content))


def test_sync_adds_only_missing_items():
    github = FakeGitHub()
    items = [
        item(1),
        item(2, author="renovate"),
        item(3, boards=[20]),  # already on its board
        item(4, author="renovate", boards=[20]),  # on the wrong board only
        item(5, repo="skipped"),
    ]
    result = sync(github, CONFIG, BOARDS, items, log=lambda _: None)
    assert github.added == [("P_20", "PR_1"), ("P_21", "PR_2"), ("P_21", "PR_4")]
    assert result.present == 1
    assert result.excluded == 1
    assert [i.node_id for i in result.added["bots"]] == ["PR_2", "PR_4"]


def test_dry_run_changes_nothing():
    github = FakeGitHub()
    result = sync(github, CONFIG, BOARDS, [item(1)], dry_run=True, log=lambda _: None)
    assert github.added == []
    assert len(result.added["human"]) == 1


def test_failures_are_collected_and_do_not_stop_the_run():
    github = FakeGitHub(fail=["PR_1"])
    result = sync(github, CONFIG, BOARDS, [item(1), item(2)], log=lambda _: None)
    assert github.added == [("P_20", "PR_2")]
    assert [i.node_id for i, _, _ in result.failed] == ["PR_1"]


def node(number, created):
    return {
        "__typename": "PullRequest",
        "id": f"PR_{number}",
        "url": f"https://github.com/osism/repo/pull/{number}",
        "repository": {"name": "repo"},
        "author": None,
        "labels": {"nodes": []},
        "projectItems": {"nodes": [{"project": {"number": 20}}]},
        "_created": created,
    }


class FakeSearch:
    """Answers search queries from a list of nodes, like GitHub would,
    including the 1000 results limit and pagination."""

    def __init__(self, nodes, page_size=2):
        self.nodes = nodes
        self.page_size = page_size
        self.queries = []

    def graphql(self, document, query, cursor):
        self.queries.append(query)
        start, end = query.split("created:")[1].split("..")
        start = dt.datetime.fromisoformat(start.replace("Z", "+00:00"))
        end = dt.datetime.fromisoformat(end.replace("Z", "+00:00"))
        hits = [n for n in self.nodes if start <= n["_created"] <= end]
        offset = int(cursor or 0)
        page = hits[offset : offset + self.page_size]
        more = offset + self.page_size < len(hits)
        return {
            "search": {
                "issueCount": len(hits),
                "pageInfo": {
                    "hasNextPage": more,
                    "endCursor": str(offset + self.page_size),
                },
                "nodes": page,
            }
        }


def test_search_paginates_and_splits_large_windows(monkeypatch):
    monkeypatch.setattr(gh, "SEARCH_LIMIT", 3)
    since = dt.datetime(2026, 12, 1, tzinfo=UTC)
    nodes = [node(n, since + dt.timedelta(hours=n)) for n in range(8)]
    github = FakeSearch(nodes)

    items = search_items(github, "osism", since, since + dt.timedelta(days=1))

    assert sorted(i.node_id for i in items) == [f"PR_{n}" for n in range(8)]
    assert len(items) == 8  # no duplicates at the window boundaries
    assert all("org:osism is:public archived:false" in q for q in github.queries)
    assert items[0].author == "ghost"
    assert items[0].boards == {20}
