import pytest
from orjson import JSONDecodeError
from pytest_httpserver import HTTPServer

import mure
from mure.models import DEFAULT_TIMEOUT, MAX_TIMEOUT, Request


def test_invalid_json(httpserver: HTTPServer):
    httpserver.expect_request("/text").respond_with_data("not json")

    response = next(mure.get([{"url": httpserver.url_for("/text")}]))

    assert response.ok

    with pytest.raises(JSONDecodeError):
        response.json()


@pytest.mark.parametrize(
    ("timeout", "expected"),
    [
        (None, DEFAULT_TIMEOUT),
        (0, DEFAULT_TIMEOUT),
        (-1, DEFAULT_TIMEOUT),
        (1, 1),
        (MAX_TIMEOUT, MAX_TIMEOUT),
        (MAX_TIMEOUT + 1, MAX_TIMEOUT),
        (600, MAX_TIMEOUT),
    ],
)
def test_timeout(timeout: int | None, expected: int):
    assert Request("GET", "https://httpbin.org/get", timeout=timeout).timeout == expected


def test_default_timeout():
    assert Request("GET", "https://httpbin.org/get").timeout == DEFAULT_TIMEOUT


def test_url_keeps_credentials_and_path_params():
    request = Request("GET", "https://User:PassWord@Example.COM:8080/a;b=C?x=1#frag")

    assert request.url == "https://User:PassWord@example.com:8080/a;b=C"
    assert request.params == {"x": ["1"]}


def test_redacted_url_masks_password():
    request = Request("GET", "https://user:secret@example.com/a?x=1")

    assert request.redacted_url == "https://user:***@example.com/a"
    assert "secret" not in repr(request)
    assert Request("GET", "https://user@example.com/").redacted_url == "https://user@example.com/"
