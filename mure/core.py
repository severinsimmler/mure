from collections.abc import Generator

from mure.cache import Cache
from mure.models import DEFAULT_TIMEOUT, Method, Request, Resource, Response
from mure.utils import fetch_responses


def delete(
    resources: list[Resource],
    *,
    batch_size: int = 5,
    cache: Cache | None = None,
) -> Generator[Response]:
    """Perform a DELETE request for each resource.

    Parameters
    ----------
    resources : list[Resource]
        Resources to request.
    batch_size : int
        Number of items to request per batch concurrently, by default 5.
    cache : Cache | None, optional
        Which kind of cache to use, by default None.

    Returns
    -------
    Generator[Response]
        The server's responses for each resource.
    """
    return _request("DELETE", resources, batch_size=batch_size, cache=cache)


def get(
    resources: list[Resource],
    *,
    batch_size: int = 5,
    cache: Cache | None = None,
) -> Generator[Response]:
    """Perform a GET request for each resource.

    Parameters
    ----------
    resources : list[Resource]
        Resources to request.
    batch_size : int
        Number of items to request per batch concurrently, by default 5.
    cache : Cache | None, optional
        Which kind of cache to use, by default None.

    Returns
    -------
    Generator[Response]
        The server's responses for each resource.
    """
    return _request("GET", resources, batch_size=batch_size, cache=cache)


def head(
    resources: list[Resource],
    *,
    batch_size: int = 5,
    cache: Cache | None = None,
) -> Generator[Response]:
    """Perform a HEAD request for each resource.

    Parameters
    ----------
    resources : list[Resource]
        Resources to request.
    batch_size : int
        Number of items to request per batch concurrently, by default 5.
    cache : Cache | None, optional
        Which kind of cache to use, by default None.

    Returns
    -------
    Generator[Response]
        The server's responses for each resource.
    """
    return _request("HEAD", resources, batch_size=batch_size, cache=cache)


def patch(
    resources: list[Resource],
    *,
    batch_size: int = 5,
    cache: Cache | None = None,
) -> Generator[Response]:
    """Perform a PATCH request for each resource.

    Parameters
    ----------
    resources : list[Resource]
        Resources to request.
    batch_size : int
        Number of items to request per batch concurrently, by default 5.
    cache : Cache | None, optional
        Which kind of cache to use, by default None.

    Returns
    -------
    Generator[Response]
        The server's responses for each resource.
    """
    return _request("PATCH", resources, batch_size=batch_size, cache=cache)


def post(
    resources: list[Resource],
    *,
    batch_size: int = 5,
    cache: Cache | None = None,
) -> Generator[Response]:
    """Perform a POST request for each resource.

    Parameters
    ----------
    resources : list[Resource]
        Resources to request.
    batch_size : int
        Number of items to request per batch concurrently, by default 5.
    cache : Cache | None, optional
        Which kind of cache to use, by default None.

    Returns
    -------
    Generator[Response]
        The server's responses for each resource.
    """
    return _request("POST", resources, batch_size=batch_size, cache=cache)


def put(
    resources: list[Resource],
    *,
    batch_size: int = 5,
    cache: Cache | None = None,
) -> Generator[Response]:
    """Perform a PUT request for each resource.

    Parameters
    ----------
    resources : list[Resource]
        Resources to request.
    batch_size : int
        Number of items to request per batch concurrently, by default 5.
    cache : Cache | None, optional
        Which kind of cache to use, by default None.

    Returns
    -------
    Generator[Response]
        The server's responses for each resource.
    """
    return _request("PUT", resources, batch_size=batch_size, cache=cache)


def _request(
    method: Method,
    resources: list[Resource],
    *,
    batch_size: int,
    cache: Cache | None,
) -> Generator[Response]:
    """Perform a request with the given HTTP method for each resource."""
    # with no worker to fire the requests, the consumer would wait forever
    if batch_size < 1:
        raise ValueError(f"batch_size must be at least 1, got {batch_size}")

    return fetch_responses(
        [
            Request(
                method,
                resource["url"],
                headers=resource.get("headers"),
                params=resource.get("params"),
                data=resource.get("data"),
                json=resource.get("json"),
                timeout=resource.get("timeout", DEFAULT_TIMEOUT),
            )
            for resource in resources
        ],
        batch_size=batch_size,
        cache=cache,
    )
