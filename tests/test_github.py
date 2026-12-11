import email.message
import io
import json
import urllib.error

import pytest

from github_project_board_sync.github import (
    MUTATION_PAUSE,
    RATE_LIMIT_WAIT,
    RETRIES,
    GitHub,
    GitHubError,
    TransientError,
)


def http_error(code, body="", headers=None):
    message = email.message.Message()
    for key, value in (headers or {}).items():
        message[key] = value
    return urllib.error.HTTPError(
        "https://api.github.com/graphql",
        code,
        "error",
        message,
        io.BytesIO(body.encode()),
    )


def ok(data):
    return io.BytesIO(json.dumps({"data": data}).encode())


class FakeUrlopen:
    """Returns or raises the given responses in order."""

    def __init__(self, *responses):
        self.responses = list(responses)
        self.calls = 0

    def __call__(self, request, timeout):
        self.calls += 1
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def client(*responses):
    waits = []
    urlopen = FakeUrlopen(*responses)
    return GitHub("token", urlopen=urlopen, sleep=waits.append), urlopen, waits


def test_success():
    github, urlopen, waits = client(ok({"x": 1}))
    assert github.graphql("query") == {"x": 1}
    assert urlopen.calls == 1
    assert waits == []


@pytest.mark.parametrize(
    "failure",
    [
        urllib.error.URLError("connection reset"),
        TimeoutError("timed out"),
        http_error(502, "bad gateway"),
    ],
)
def test_transient_failures_are_retried_with_backoff(failure):
    github, urlopen, waits = client(failure, failure, ok({"x": 1}))
    assert github.graphql("query") == {"x": 1}
    assert urlopen.calls == 3
    assert waits == [5.0, 10.0]


def test_retry_after_is_honoured():
    github, _, waits = client(
        http_error(403, "secondary rate limit", {"Retry-After": "17"}), ok({})
    )
    github.graphql("query")
    assert waits == [17.0]


@pytest.mark.parametrize(
    "failure",
    [
        http_error(429),
        http_error(403, "You have exceeded a secondary rate limit"),
    ],
)
def test_rate_limits_without_retry_after_wait_a_minute(failure):
    github, _, waits = client(failure, ok({}))
    github.graphql("query")
    assert waits == [RATE_LIMIT_WAIT]


def test_gives_up_after_the_last_retry():
    failures = [http_error(503)] * (RETRIES + 1)
    github, urlopen, _ = client(*failures)
    with pytest.raises(TransientError, match="HTTP 503"):
        github.graphql("query")
    assert urlopen.calls == RETRIES + 1


@pytest.mark.parametrize(
    "failure",
    [http_error(401, "Bad credentials"), http_error(403, "Resource not accessible")],
)
def test_permanent_failures_are_not_retried(failure):
    github, urlopen, waits = client(failure)
    with pytest.raises(GitHubError) as raised:
        github.graphql("query")
    assert not isinstance(raised.value, TransientError)
    assert urlopen.calls == 1
    assert waits == []


def test_graphql_errors_are_not_retried():
    response = io.BytesIO(json.dumps({"errors": [{"message": "nope"}]}).encode())
    github, urlopen, _ = client(response)
    with pytest.raises(GitHubError, match="nope"):
        github.graphql("query")
    assert urlopen.calls == 1


def test_mutations_are_paced_even_when_they_fail():
    github, _, waits = client(ok({}), http_error(401))
    github.mutate("mutation")
    with pytest.raises(GitHubError):
        github.mutate("mutation")
    assert waits == [MUTATION_PAUSE, MUTATION_PAUSE]
