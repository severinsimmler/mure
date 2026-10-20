import time
from collections.abc import Callable, Iterator

from pytest_httpserver.httpserver import Request, Response


def delayed(seconds: float, body: str = "") -> Callable[[Request], Response]:
    """Return a handler that responds after the given number of seconds."""

    def handler(_: Request) -> Response:
        time.sleep(seconds)
        return Response(body)

    return handler


def trickle(_: Request) -> Response:
    """Respond with a body whose every chunk is fast, but which takes 5 seconds in total."""

    def body() -> Iterator[bytes]:
        for _ in range(10):
            yield b"x"
            time.sleep(0.5)

    return Response(body(), headers={"Content-Length": "10"})
