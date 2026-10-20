import time
from threading import Lock

from handlers import delayed, trickle
from pytest_httpserver import HTTPServer
from werkzeug import Request as ServerRequest
from werkzeug import Response as ServerResponse

import mure
from mure.iterator import WINDOW_FACTOR
from mure.models import Resource


def test_order_is_preserved(httpserver: HTTPServer):
    delays = [0.3, 0.0, 0.2, 0.0, 0.1]
    for i, seconds in enumerate(delays):
        httpserver.expect_request(
            "/delay",
            query_string=f"i={i}",
        ).respond_with_handler(delayed(seconds, str(i)))

    resources: list[Resource] = [
        {
            "url": httpserver.url_for("/delay"),
            "params": {"i": str(i)},
        }
        for i in range(len(delays))
    ]

    responses = list(mure.get(resources, batch_size=5))

    assert [response.text for response in responses] == ["0", "1", "2", "3", "4"]


def test_batch_size_bounds_concurrency():
    # the default server fixture handles one request at a time, which would hide
    # any concurrency on the client side
    server = HTTPServer(threaded=True)
    server.start()

    lock = Lock()
    in_flight = 0
    peak = 0

    def handler(_: ServerRequest) -> ServerResponse:
        nonlocal in_flight, peak

        with lock:
            in_flight += 1
            peak = max(peak, in_flight)

        time.sleep(0.2)

        with lock:
            in_flight -= 1

        return ServerResponse("")

    server.expect_request("/delay").respond_with_handler(handler)

    resources: list[Resource] = [
        {
            "url": server.url_for("/delay"),
            "params": {"i": str(i)},
        }
        for i in range(12)
    ]

    try:
        list(mure.get(resources, batch_size=3))
    finally:
        server.clear()
        server.stop()

    # at most 3 at a time, but more than one by one
    assert peak == 3


def test_nothing_is_fired_before_consuming(httpserver: HTTPServer):
    httpserver.expect_request("/get").respond_with_json({})

    responses = mure.get([{"url": httpserver.url_for("/get")}])
    time.sleep(0.2)

    assert httpserver.log == []

    responses.close()


def test_stopping_early_cancels_remaining_requests(httpserver: HTTPServer):
    httpserver.expect_request("/delay").respond_with_handler(delayed(0.05))

    batch_size = 2
    resources: list[Resource] = [
        {
            "url": httpserver.url_for("/delay"),
            "params": {"i": str(i)},
        }
        for i in range(50)
    ]

    for _ in mure.get(resources, batch_size=batch_size):
        break

    # requests still being handled are only logged once they are finished
    time.sleep(0.2)

    # the consumed response plus at most what may be fetched ahead of the consumer
    assert len(httpserver.log) <= 1 + WINDOW_FACTOR * batch_size


def test_slow_consumer_bounds_requests_ahead(httpserver: HTTPServer):
    httpserver.expect_request("/get").respond_with_json({})

    batch_size = 3
    resources: list[Resource] = [
        {
            "url": httpserver.url_for("/get"),
            "params": {"i": str(i)},
        }
        for i in range(50)
    ]

    responses = mure.get(resources, batch_size=batch_size)
    next(responses)
    time.sleep(0.5)

    # the consumed response plus what may be fetched ahead of the consumer
    assert len(httpserver.log) <= 1 + WINDOW_FACTOR * batch_size

    assert len(list(responses)) == 49
    assert len(httpserver.log) == 50


def test_timeout_limits_whole_request(httpserver: HTTPServer):
    httpserver.expect_request("/trickle").respond_with_handler(trickle)

    start = time.monotonic()
    response = next(mure.get([{"url": httpserver.url_for("/trickle"), "timeout": 1}]))

    assert time.monotonic() - start < 3
    assert response.status == 0
    assert response.reason is not None and "within 1s" in response.reason
