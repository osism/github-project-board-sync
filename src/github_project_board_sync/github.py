"""Access to the GitHub GraphQL API."""

import datetime as dt
import json
import sys
import time
import urllib.error
import urllib.request
from dataclasses import dataclass

GRAPHQL_URL = "https://api.github.com/graphql"
SEARCH_LIMIT = 1000  # GitHub search never returns more results per query

# GitHub asks clients to send requests that change content one at a time and
# at least one second apart; going faster can trigger its secondary rate
# limits, which answer with 403/429 and may block the token for a while.
MUTATION_PAUSE = 1.0

# Transient failures (network errors, 5xx, rate limits) are retried with
# backoff: 5s, 10s, 20s. Rate limit answers without a Retry-After header are
# retried after a minute, as GitHub's documentation asks.
RETRIES = 3
RETRY_BACKOFF = 5.0
RATE_LIMIT_WAIT = 60.0
MAX_WAIT = 300.0


class GitHubError(Exception):
    pass


class TransientError(GitHubError):
    """A failure worth retrying; wait is the time to wait before that."""

    def __init__(self, message, wait=None):
        super().__init__(message)
        self.wait = wait


def _retry_after(error):
    value = error.headers.get("Retry-After") if error.headers else None
    try:
        return min(float(value), MAX_WAIT) if value is not None else None
    except ValueError:
        return None


def _http_error(error):
    body = error.read().decode(errors="replace")
    message = f"HTTP {error.code}: {body}"
    rate_limited = error.code == 429 or (
        error.code == 403
        and (error.headers.get("Retry-After") or "rate limit" in body.lower())
    )
    if rate_limited:
        return TransientError(message, _retry_after(error) or RATE_LIMIT_WAIT)
    if error.code >= 500:
        return TransientError(message, _retry_after(error))
    return GitHubError(message)


class GitHub:
    def __init__(self, token, urlopen=urllib.request.urlopen, sleep=time.sleep):
        self.token = token
        self.urlopen = urlopen
        self.sleep = sleep

    def _request(self, document, variables):
        request = urllib.request.Request(
            GRAPHQL_URL,
            data=json.dumps({"query": document, "variables": variables}).encode(),
            headers={
                "Authorization": f"bearer {self.token}",
                "Content-Type": "application/json",
            },
        )
        try:
            with self.urlopen(request, timeout=60) as response:
                result = json.load(response)
        except urllib.error.HTTPError as error:
            raise _http_error(error) from error
        except (urllib.error.URLError, TimeoutError, ConnectionError) as error:
            raise TransientError(f"Network error: {error}") from error
        if result.get("errors"):
            raise GitHubError(json.dumps(result["errors"]))
        return result["data"]

    def graphql(self, document, **variables):
        """Send a query or mutation, retrying transient failures.

        Retrying a mutation is safe here: the only one used, adding an item
        to a board, is idempotent.
        """
        for attempt in range(RETRIES + 1):
            try:
                return self._request(document, variables)
            except TransientError as error:
                if attempt == RETRIES:
                    raise
                wait = error.wait or RETRY_BACKOFF * 2**attempt
                print(f"{error}; retrying in {wait:.0f}s", file=sys.stderr)
                self.sleep(wait)
        raise AssertionError("unreachable")

    def mutate(self, document, **variables):
        """Like graphql(), followed by MUTATION_PAUSE (see there)."""
        try:
            return self.graphql(document, **variables)
        finally:
            # GitHub's secondary rate limits are much stricter for requests
            # that change content than for reads, and GitHub asks clients to
            # send such requests one at a time, at least one second apart.
            # Going faster risks 403/429 answers and a temporary block of
            # the token. The job runs unattended, so the pause costs nothing
            # that matters: about one second per item added. It also follows
            # failed mutations, which may still count against the limit.
            self.sleep(MUTATION_PAUSE)


# --------------------------------------------------------------------------
# Items


@dataclass
class Item:
    """The state of one issue or PR that rules are evaluated against."""

    node_id: str
    url: str
    kind: str  # "issue" or "pr"
    repo: str  # repository name without the organization
    author: str  # login; bots without the "[bot]" suffix, e.g. "renovate"
    labels: list
    boards: set  # numbers of the boards the item is on already


_ITEM_FIELDS = """
    id
    url
    repository { name }
    author { login }
    labels(first: 50) { nodes { name } }
    projectItems(first: 20) { nodes { project { number } } }
"""

SEARCH_QUERY = f"""
query($query: String!, $cursor: String) {{
  search(query: $query, type: ISSUE, first: 100, after: $cursor) {{
    issueCount
    pageInfo {{ hasNextPage endCursor }}
    nodes {{
      __typename
      ... on Issue {{ {_ITEM_FIELDS} }}
      ... on PullRequest {{ {_ITEM_FIELDS} }}
    }}
  }}
}}
"""


def to_item(node):
    return Item(
        node_id=node["id"],
        url=node["url"],
        kind="pr" if node["__typename"] == "PullRequest" else "issue",
        repo=node["repository"]["name"],
        # author is null for deleted accounts
        author=(node["author"] or {}).get("login", "ghost"),
        labels=[label["name"] for label in node["labels"]["nodes"]],
        boards={
            item["project"]["number"]
            for item in node["projectItems"]["nodes"]
            if item.get("project")
        },
    )


def iso(timestamp):
    return timestamp.strftime("%Y-%m-%dT%H:%M:%SZ")


def search_items(github, org, since, until):
    """All issues and PRs created in [since, until) in the public,
    non-archived repositories of org.

    GitHub search returns at most 1000 results per query, so larger windows
    are split in half until each part fits.
    """
    query = (
        f"org:{org} is:public archived:false "
        f"created:{iso(since)}..{iso(until - dt.timedelta(seconds=1))}"
    )
    items, cursor = [], None
    while True:
        data = github.graphql(SEARCH_QUERY, query=query, cursor=cursor)["search"]
        if data["issueCount"] > SEARCH_LIMIT:
            middle = (since + (until - since) / 2).replace(microsecond=0)
            if middle <= since:
                raise GitHubError(f"Too many results within one second: {query}")
            return search_items(github, org, since, middle) + search_items(
                github, org, middle, until
            )
        items += [to_item(node) for node in data["nodes"] if node]
        if not data["pageInfo"]["hasNextPage"]:
            return items
        cursor = data["pageInfo"]["endCursor"]


# --------------------------------------------------------------------------
# Projects


PROJECT_QUERY = """
query($org: String!, $number: Int!) {
  organization(login: $org) { projectV2(number: $number) { id title } }
}
"""

ADD_MUTATION = """
mutation($project: ID!, $content: ID!) {
  addProjectV2ItemById(input: {projectId: $project, contentId: $content}) {
    item { id }
  }
}
"""


@dataclass
class Board:
    name: str  # name in the configuration
    number: int
    id: str
    title: str


def get_board(github, org, name, number):
    project = github.graphql(PROJECT_QUERY, org=org, number=number)
    project = project["organization"]["projectV2"]
    if project is None:
        raise GitHubError(f"Project {number} of {org} not found")
    return Board(name=name, number=number, id=project["id"], title=project["title"])


def add_to_board(github, board, item):
    """Add an item to a board; adding an item that is on it already is a no-op."""
    github.mutate(ADD_MUTATION, project=board.id, content=item.node_id)
