import pytest
from orjson import JSONDecodeError
from pytest_httpserver import HTTPServer

import mure
from mure.models import DEFAULT_TIMEOUT, Request


def test_invalid_json(httpserver: HTTPServer):
    httpserver.expect_request("/text").respond_with_data("not json")

    response = next(mure.get([{"url": httpserver.url_for("/text")}]))

    assert response.ok

    with pytest.raises(JSONDecodeError):
        response.json()


@pytest.mark.parametrize("timeout", [1, 30, 600])
def test_timeout(timeout: int):
    assert Request("GET", "https://httpbin.org/get", timeout=timeout).timeout == timeout


@pytest.mark.parametrize("timeout", [None, 0, -1, True, 1.5, "10"])
def test_invalid_timeout(timeout):
    with pytest.raises(ValueError, match="timeout must be a positive integer"):
        Request("GET", "https://httpbin.org/get", timeout=timeout)


def test_resource_with_invalid_timeout():
    with pytest.raises(ValueError, match="timeout must be a positive integer"):
        mure.get([{"url": "https://httpbin.org/get", "timeout": None}])


def test_default_timeout():
    assert Request("GET", "https://httpbin.org/get").timeout == DEFAULT_TIMEOUT


def test_url_keeps_credentials_and_path_params():
    request = Request("GET", "https://User:PassWord@Example.COM:8080/a;b=C?x=1#frag")

    assert request.url == "https://User:PassWord@example.com:8080/a;b=C"
    assert request.params == {"x": ["1"]}
