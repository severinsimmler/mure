import dataclasses
import importlib.util
from http import HTTPStatus
from pathlib import Path

import pytest
from handlers import trickle
from pytest import MonkeyPatch
from pytest_httpserver import HTTPServer

import mure
from mure.cache.config import CacheConfig
from mure.cache.storage import FileStorage, MemoryStorage, SQLiteStorage, Storage
from mure.models import Request, Resource


@pytest.fixture
def cwd(tmp_path: Path, monkeypatch: MonkeyPatch) -> Path:
    # the caches are stored in the current working directory
    monkeypatch.chdir(tmp_path)
    return tmp_path


@pytest.fixture(params=[MemoryStorage, FileStorage, SQLiteStorage])
def cache(request: pytest.FixtureRequest, cwd: Path) -> CacheConfig:
    storage: Storage = request.param()
    return CacheConfig(storage=storage)


def test_cache_reuses_responses(httpserver: HTTPServer, cache: CacheConfig):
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

    # the same storage is reused by the second call (which runs its own event loop)
    assert len(httpserver.log) == 2
    assert [r.content for r in second] == [r.content for r in first]
    assert all(r.is_cached for r in second)


def test_cache_survives_early_exit(httpserver: HTTPServer, cache: CacheConfig):
    httpserver.expect_request("/get").respond_with_json({})

    resources: list[Resource] = [{"url": httpserver.url_for("/get")}] * 3

    # abandoning the first call must close its connection without breaking the storage
    for _ in mure.get(resources, batch_size=1, cache=cache):
        break

    assert all(r.ok for r in mure.get(resources, batch_size=1, cache=cache))


def test_cache_status_codes(httpserver: HTTPServer, cache: CacheConfig):
    httpserver.expect_request("/ok").respond_with_data("ok")
    httpserver.expect_request("/missing").respond_with_data("", status=404)

    cache = dataclasses.replace(cache, status_codes=frozenset({HTTPStatus.OK}))
    resources: list[Resource] = [
        {"url": httpserver.url_for("/ok")},
        {"url": httpserver.url_for("/missing")},
    ]

    list(mure.get(resources, batch_size=1, cache=cache))
    second = list(mure.get(resources, batch_size=1, cache=cache))

    # only the 200 is cached, the 404 is requested again
    assert [r.is_cached for r in second] == [True, False]
    assert [request.path for request, _ in httpserver.log] == ["/ok", "/missing", "/missing"]


def test_fresh_responses_are_not_flagged_as_cached(httpserver: HTTPServer, cache: CacheConfig):
    httpserver.expect_request("/get").respond_with_json({})

    responses = list(mure.get([{"url": httpserver.url_for("/get")}], cache=cache))

    assert not responses[0].is_cached


def test_cache_config_is_frozen():
    cache = CacheConfig(storage=MemoryStorage())

    with pytest.raises(dataclasses.FrozenInstanceError):
        cache.status_codes = frozenset({HTTPStatus.OK})  # type: ignore[misc]


def test_cache_skips_failed_requests(httpserver: HTTPServer, cache: CacheConfig):
    httpserver.expect_request("/trickle").respond_with_handler(trickle)

    resources: list[Resource] = [
        {"url": httpserver.url_for("/trickle"), "timeout": 1},
        {"url": httpserver.url_for("/trickle"), "timeout": 1},
    ]

    responses = list(mure.get(resources, batch_size=1, cache=cache))

    assert [response.status for response in responses] == [0, 0]
    # the server only logs a request once its (trickling) handler is done, so check the
    # flag instead of the server's log
    assert not any(response.is_cached for response in responses)


def test_corrupt_file_cache_is_a_miss(httpserver: HTTPServer, cwd: Path):
    httpserver.expect_request("/get").respond_with_json({})

    url = httpserver.url_for("/get")
    directory = cwd / ".mure-cache"
    directory.mkdir()

    file_cache = CacheConfig(storage=FileStorage())

    Path(directory, f"{Request('GET', url).sha256()}.msgpack").write_bytes(b"\xc1garbage")

    response = next(mure.get([{"url": url}], cache=file_cache))

    assert response.ok
    assert len(httpserver.log) == 1

    # the corrupt file has been replaced, without leaving temporary files behind
    assert next(mure.get([{"url": url}], cache=file_cache)).ok
    assert len(httpserver.log) == 1
    assert [p.suffix for p in directory.iterdir()] == [".msgpack"]


def test_memory_storages_are_independent(httpserver: HTTPServer):
    httpserver.expect_request("/get").respond_with_json({})

    resources: list[Resource] = [{"url": httpserver.url_for("/get")}]

    list(mure.get(resources, cache=CacheConfig(storage=MemoryStorage())))
    response = next(mure.get(resources, cache=CacheConfig(storage=MemoryStorage())))

    assert not response.is_cached
    assert len(httpserver.log) == 2


def test_memory_cache_is_not_altered_by_consumer(httpserver: HTTPServer):
    httpserver.expect_request("/get").respond_with_data("original")

    cache = CacheConfig(storage=MemoryStorage())
    resources: list[Resource] = [{"url": httpserver.url_for("/get")}]

    first = next(mure.get(resources, cache=cache))
    first.content = b"altered"

    # the cache holds a copy of the response, so altering the original has no effect
    second = next(mure.get(resources, cache=cache))
    assert second.is_cached
    assert second.text == "original"


def test_sqlite_storage_custom_filepath(httpserver: HTTPServer, cwd: Path):
    httpserver.expect_request("/get").respond_with_json({})

    filepath = cwd / "nested" / "cache.sqlite"
    filepath.parent.mkdir()
    cache = CacheConfig(storage=SQLiteStorage(filepath))
    resources: list[Resource] = [{"url": httpserver.url_for("/get")}]

    list(mure.get(resources, cache=cache))

    assert filepath.exists()
    assert not (cwd / ".mure-cache.sqlite").exists()

    # a new storage object pointing to the same file reuses the responses
    response = next(mure.get(resources, cache=CacheConfig(storage=SQLiteStorage(filepath))))

    assert response.is_cached
    assert len(httpserver.log) == 1


def test_file_storage_custom_directory(httpserver: HTTPServer, cwd: Path):
    httpserver.expect_request("/get").respond_with_json({})

    directory = cwd / "nested" / "responses"
    cache = CacheConfig(storage=FileStorage(directory))
    resources: list[Resource] = [{"url": httpserver.url_for("/get")}]

    list(mure.get(resources, cache=cache))

    assert [p.suffix for p in directory.iterdir()] == [".msgpack"]
    assert not (cwd / ".mure-cache").exists()

    response = next(mure.get(resources, cache=CacheConfig(storage=FileStorage(directory))))

    assert response.is_cached
    assert len(httpserver.log) == 1


def test_storage_is_only_created_when_consuming(cwd: Path):
    storage = FileStorage()

    mure.get([{"url": "invalid"}], cache=CacheConfig(storage=storage)).close()

    assert not storage.directory.exists()


@pytest.mark.parametrize(
    ("storage", "extra"),
    [(SQLiteStorage, "databank"), (FileStorage, "msgpack")],
)
def test_storage_requires_extras(monkeypatch: MonkeyPatch, storage: type[Storage], extra: str):
    find_spec = importlib.util.find_spec
    monkeypatch.setattr(
        importlib.util,
        "find_spec",
        lambda name, *args: None if name == extra else find_spec(name, *args),
    )

    with pytest.raises(ImportError, match="extra dependencies"):
        storage()
