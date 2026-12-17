import asyncio
import contextlib
import os
from asyncio import CancelledError, Task, TaskGroup
from collections.abc import AsyncIterator, Iterator
from types import TracebackType
from typing import Self

from httpx2 import AsyncClient, Limits

from mure.cache.config import CacheConfig
from mure.cache.storage import StorageConnection
from mure.logging import Logger
from mure.models import Request, Response
from mure.queue import Queue

LOGGER = Logger(__name__)

# how many responses may be fetched ahead of the consumer, as a multiple of the batch size
WINDOW_FACTOR = 2


class AsyncResponseIterator(AsyncIterator[Response]):
    """Iterator that fetches responses concurrently."""

    def __init__(
        self,
        requests: list[Request],
        *,
        batch_size: int = 5,
        cache: CacheConfig | None = None,
    ):
        """Initialize a response iterator.

        Parameters
        ----------
        requests : list[Request]
            Resources to request.
        batch_size : int, optional
            Number of resources to request concurrently, by default 5.
        cache : CacheConfig | None, optional
            Which kind of cache to use, by default None.
        """
        self.requests = requests
        self.num_requests = len(requests)
        self.batch_size = batch_size
        self._cache = cache
        self._log_errors = bool(os.environ.get("MURE_LOG_ERRORS"))
        self._queue = Queue(self.num_requests, window=WINDOW_FACTOR * batch_size)
        self._task = None
        self._is_cleaned_up = False

    def __aiter__(self) -> Self:
        """Return the async iterator."""
        return self

    async def __anext__(self) -> Response:
        """Return the next response (or raise StopAsyncIteration).

        Returns
        -------
        Response
            The next response.

        Raises
        ------
        StopAsyncIteration
            If there are no more responses to fetch.
        """
        response = await self.aconsume_next_response()

        if response is None:
            await self.acleanup()
            raise StopAsyncIteration

        return response

    async def __aenter__(self):
        """Enter async context."""
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ):
        """Exit async context."""
        await self.acleanup()

    async def acleanup(self):
        """Clean up resources."""
        if self._is_cleaned_up:
            return

        self._is_cleaned_up = True

        if self._task and not self._task.done():
            # if every response has been consumed, the task is only closing its HTTP
            # session, which should not be interrupted
            if not self._queue.is_exhausted:
                self._task.cancel()

            with contextlib.suppress(CancelledError):
                await self._task

    async def aconsume_next_response(self) -> Response | None:
        """Consume the next response.

        Returns
        -------
        Response | None
            Next response, or None if there are no more responses to consume.
        """
        if self._task is None:
            self._task = asyncio.create_task(self._afetch_responses())
            self._task.add_done_callback(self._abort_on_error)

        if self._task.done() and self._queue.is_empty:
            return None

        return await self._queue.get_next()

    def _abort_on_error(self, task: Task):
        """Unblock the queue if fetching the responses failed.

        Without this, an exception in the fetching task would leave the consumer
        waiting for a response that is never going to arrive.

        Parameters
        ----------
        task : Task
            The finished task that fetched the responses.
        """
        if task.cancelled():
            return

        if error := task.exception():
            self._queue.abort(error)

    async def _asend_request(
        self,
        session: AsyncClient,
        storage: StorageConnection | None,
        request: Request,
        priority: int,
    ) -> Response:
        """Perform an HTTP request.

        Parameters
        ----------
        session : AsyncClient
            HTTP session to use.
        storage : StorageConnection | None
            Storage connection to the cache, if any.
        request : Request
            Resource to request.
        priority : int
            Priority of the request.

        Returns
        -------
        Response
            The server's response.
        """
        if storage is not None and (response := await storage.aget_response(request)):
            LOGGER.debug(f"Retrieved cached response for {request.url} with priority {priority}")
            return response

        try:
            _request = session.build_request(
                method=request.method,
                url=request.url,
                data=request.data,
                json=request.json,
                params=request.params,
                headers=request.headers,
                timeout=request.timeout,
            )

            LOGGER.debug(f"Start firing request with priority {priority}")

            # the timeouts of the HTTP client apply to each operation (connect, every read,
            # ...) separately, so a server trickling data could keep a request busy forever
            # without a deadline for the whole request, including redirects
            deadline = asyncio.timeout(request.timeout)

            try:
                async with deadline:
                    # send the request...
                    response = await session.send(
                        _request,
                        follow_redirects=session.follow_redirects,
                    )

                    LOGGER.debug(f"Finished firing request with priority {priority}")

                    # ...and read the content
                    content = await response.aread()
            except TimeoutError as error:
                # any other TimeoutError raised by the client is not about the deadline
                if not deadline.expired():
                    raise

                raise TimeoutError(f"Request didn't complete within {request.timeout}s") from error

            response = Response(
                status=response.status_code,
                reason=response.reason_phrase,
                ok=response.is_success,
                content=content,
                encoding=response.encoding,
                url=str(response.url),
                headers=dict(response.headers),
            )
        except Exception as error:
            if self._log_errors:
                LOGGER.error(error)

            response = Response(
                status=0,
                reason=repr(error),
                ok=False,
                url="",
                content=b"",
                encoding="utf-8",
                headers={},
            )

        # a failed request (e.g. a timeout or a connection error) is most likely transient,
        # so caching it would make the failure permanent
        if (
            storage is not None
            and self._cache is not None
            and response.status != 0
            and (self._cache.status_codes is None or response.status in self._cache.status_codes)
        ):
            await storage.asave_response(request, response)

        return response

    async def _afetch_responses_worker(
        self,
        session: AsyncClient,
        storage: StorageConnection | None,
        requests: Iterator[tuple[int, Request]],
    ):
        """Fetch responses until the shared iterator of requests is exhausted.

        Pulling from a shared iterator instead of scheduling one task per request keeps
        the number of pending tasks (and pre-built HTTP requests) bounded by the batch
        size, so the first response does not have to wait for all requests to be set up.

        Parameters
        ----------
        session : AsyncClient
            HTTP session to use.
        storage : StorageConnection | None
            Storage connection to the cache, if any.
        requests : Iterator[tuple[int, Request]]
            Shared iterator yielding the priority and the resource to request.
        """
        # pulling from the iterator is atomic, because there is no await in between
        task = asyncio.current_task()

        for priority, request in requests:
            # the http client may absorb a cancellation that arrives while it is closing a
            # connection and return normally, so check explicitly instead of firing (or
            # waiting to fire) yet another request nobody is going to consume
            if task is not None and task.cancelling():
                raise CancelledError

            # do not fetch arbitrarily far ahead of a slow consumer
            await self._queue.wait_for_slot(priority)

            LOGGER.debug(f"Scheduling request with priority {priority}")

            response = await self._asend_request(session, storage, request, priority)

            await self._queue.put(priority, response)

    async def _afetch_responses(self):
        """Fetch all responses concurrently."""
        # shared by all workers, so that at most batch_size requests are in flight
        requests = iter(enumerate(self.requests))

        # the default pool would cap concurrency at 100 connections (20 kept alive),
        # regardless of the batch size
        limits = Limits(
            max_connections=self.batch_size,
            max_keepalive_connections=self.batch_size,
        )

        # the connection is opened within this run's event loop and closed with it, so the
        # storage itself can be reused across runs
        async with (
            self._cache.storage.aopen() if self._cache else contextlib.nullcontext() as storage,
            AsyncClient(follow_redirects=True, http2=True, limits=limits) as session,
            TaskGroup() as task_group,
        ):
            for _ in range(min(self.batch_size, self.num_requests)):
                task_group.create_task(self._afetch_responses_worker(session, storage, requests))
