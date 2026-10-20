from pathlib import Path

import pytest
from handlers import trickle
from pytest import MonkeyPatch
from pytest_httpserver import HTTPServer

import mure
from mure.cache import Cache
from mure.models import Request, Resource


@pytest.fixture
def cwd(tmp_path: Path, monkeypatch: MonkeyPatch) -> Path:
    # the caches are stored in the current working directory
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.mark.parametrize("cache", [Cache.MEMORY, Cache.FILE, Cache.SQLITE])
def test_cache_reuses_responses(httpserver: HTTPServer, cache: Cache):
    httpserver.expect_request(
        "/post",
        method="POST",
        json={"foo": "bar"},
    ).respond_with_data("json")
    httpserver.expect_request("/post", method="POST").respond_with_data("empty")

    resources: list[Resource] = [
        {"url": httpserver.url_for("/post")},
        {"url": httpserver.url_for("/post"), "json": {"foo": "bar"}},
        {"url": httpserver.url_for("/post")},
    ]

    first = list(mure.post(resources, batch_size=1, cache=cache))

    assert len(httpserver.log) == 2
    assert [r.text for r in first] == ["empty", "json", "empty"]

    second = list(mure.post(resources, batch_size=1, cache=cache))

    # the memory cache only lives within a single call
    assert len(httpserver.log) == (4 if cache == Cache.MEMORY else 2)
    assert [r.content for r in second] == [r.content for r in first]


@pytest.mark.parametrize("cache", [Cache.MEMORY, Cache.FILE, Cache.SQLITE])
def test_cache_skips_failed_requests(httpserver: HTTPServer, cache: Cache):
    httpserver.expect_request("/trickle").respond_with_handler(trickle)

    resources: list[Resource] = [
        {"url": httpserver.url_for("/trickle"), "timeout": 1},
        {"url": httpserver.url_for("/trickle"), "timeout": 1},
    ]

    responses = list(mure.get(resources, batch_size=1, cache=cache))

    assert [response.status for response in responses] == [0, 0]
    assert len(httpserver.log) == 2


def test_corrupt_file_cache_is_a_miss(httpserver: HTTPServer, cwd: Path):
    httpserver.expect_request("/get").respond_with_json({})

    url = httpserver.url_for("/get")
    directory = cwd / ".mure-cache"
    directory.mkdir()

    Path(directory, f"{Request('GET', url).sha256()}.msgpack").write_bytes(b"\xc1garbage")

    response = next(mure.get([{"url": url}], cache=Cache.FILE))

    assert response.ok
    assert len(httpserver.log) == 1

    # the corrupt file has been replaced, without leaving temporary files behind
    assert next(mure.get([{"url": url}], cache=Cache.FILE)).ok
    assert len(httpserver.log) == 1
    assert [p.suffix for p in directory.iterdir()] == [".msgpack"]
