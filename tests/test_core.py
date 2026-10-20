import pytest
from pytest_httpserver import HTTPServer

import mure
from mure.models import Resource, Response


def test_get(server: HTTPServer):
    server.expect_request("/get").respond_with_json({})

    resources: list[Resource] = [
        {"url": server.url_for("/get")},
        {"url": server.url_for("/get"), "params": {"foo": "bar"}},
        {"url": "invalid"},
    ]

    responses: list[Response] = list(mure.get(resources, batch_size=2))

    assert len(responses) == 3
    assert responses[0].ok
    assert responses[1].ok
    assert not responses[2].ok
    assert sorted(request.query_string for request, _ in server.log) == [b"", b"foo=bar"]


def test_post(server: HTTPServer):
    server.expect_request(
        "/post",
        method="POST",
        json={"foo": "bar"},
    ).respond_with_data("json")
    server.expect_request("/post", method="POST").respond_with_data("empty")

    resources: list[Resource] = [
        {"url": server.url_for("/post")},
        {"url": server.url_for("/post"), "json": {"foo": "bar"}},
    ]

    responses = list(mure.post(resources))

    assert [response.text for response in responses] == ["empty", "json"]


def test_failed_request_does_not_raise():
    response = next(mure.get([{"url": "invalid"}]))

    assert not response.ok
    assert response.status == 0
    assert response.reason is not None and "UnsupportedProtocol" in response.reason


@pytest.mark.parametrize("batch_size", [0, -1])
def test_invalid_batch_size(batch_size: int):
    with pytest.raises(ValueError, match="batch_size"):
        mure.get([{"url": "invalid"}], batch_size=batch_size)
