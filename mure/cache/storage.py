import asyncio
import importlib.util
from abc import ABC, abstractmethod
from asyncio import CancelledError, Lock
from collections.abc import AsyncGenerator
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from pathlib import Path
from typing import TYPE_CHECKING

import orjson

from mure.logging import Logger
from mure.models import Request, Response

if TYPE_CHECKING:
    from databank import AsyncDatabase
    from databank.query import QueryCollection

LOGGER = Logger(__name__)


class StorageConnection(ABC):
    """Abstract connection to a storage."""

    @abstractmethod
    async def asave_response(self, request: Request, response: Response):
        """Save a response to the storage.

        Parameters
        ----------
        request : Request
            Resource requested.
        response : Response
            Response to save.
        """

    @abstractmethod
    async def aget_response(self, request: Request) -> Response | None:
        """Get a cached response for a request.

        Parameters
        ----------
        request : Request
            Resource to request.

        Returns
        -------
        Response | None
            Cached response, or None if not found.
        """


class Storage(ABC):
    """Abstract storage class."""

    @abstractmethod
    def aopen(self) -> AbstractAsyncContextManager[StorageConnection]:
        """Open a connection to the storage, setting it up if necessary.

        Returns
        -------
        AbstractAsyncContextManager[Connection]
            Context manager yielding the connection and closing it on exit.
        """


class SQLiteConnection(StorageConnection):
    """Connection to a SQLite storage."""

    def __init__(self, db: AsyncDatabase, queries: QueryCollection):
        """Initialize connection.

        Parameters
        ----------
        db : AsyncDatabase
            Open database.
        queries : QueryCollection
            Queries to read and write responses.
        """
        self._db = db
        self._queries = queries
        self._lock = Lock()

    async def asave_response(self, request: Request, response: Response):
        """Save a response to the cache.

        Parameters
        ----------
        request : Request
            Resource requested.
        response : Response
            Response to save.
        """
        async with self._lock:
            try:
                await self._db.aexecute(
                    self._queries["save_response"],
                    params={
                        "key": request.sha256(),
                        "url": response.url,
                        "headers": orjson.dumps(response.headers).decode("utf-8"),
                        "status": response.status,
                        "ok": response.ok,
                        "reason": response.reason,
                        "content": response.content,
                        "encoding": response.encoding,
                    },
                )
            except Exception as error:
                LOGGER.warning(f"Failed to save response for {request.netloc}: {error}")

    async def aget_response(self, request: Request) -> Response | None:
        """Get a cached response for a request.

        Parameters
        ----------
        request : Request
            Resource to request.

        Returns
        -------
        Response | None
            Cached response, or None if not found.
        """
        async with self._lock:
            try:
                if record := await self._db.afetch_one(
                    self._queries["get_response"],
                    params={"key": request.sha256()},
                ):
                    return Response(
                        ok=bool(record["ok"]),
                        status=record["status"],
                        reason=record["reason"],
                        url=record["url"],
                        content=record["content"],
                        encoding=record["encoding"],
                        headers=orjson.loads(record["headers"]),
                        is_cached=True,
                    )
            except Exception as error:
                LOGGER.warning(f"Failed to get response for {request.netloc}: {error}")

        return None


class SQLiteStorage(Storage):
    """SQLite storage for HTTP responses."""

    def __init__(self, filepath: Path | None = None):
        """Initialize storage.

        Parameters
        ----------
        filepath : Path | None, optional
            Path to the database, by default `.mure-cache.sqlite` in the current working
            directory.
        """
        if not importlib.util.find_spec("databank"):
            raise ImportError("Install mure with the `sqlite` extra dependencies")

        self.filepath = filepath or Path.cwd() / ".mure-cache.sqlite"

    @asynccontextmanager
    async def aopen(self) -> AsyncGenerator[SQLiteConnection]:
        """Open a connection to the database, creating the table if necessary.

        Yields
        ------
        SQLiteConnection
            Connection to the database.
        """
        from databank import AsyncDatabase
        from databank.query import QueryCollection

        queries = QueryCollection.from_file(Path(__file__).parent / "queries.sql")
        db = AsyncDatabase(f"sqlite+aiosqlite:///{self.filepath}")

        try:
            await db.aexecute(queries["create_table"])
            yield SQLiteConnection(db, queries)
        finally:
            # the consumer may stop iterating at any time (e.g. by breaking out of the
            # loop), which cancels this task; closing the database must not be
            # interrupted halfway through, otherwise connections are left dangling
            task = asyncio.create_task(db.aclose())

            try:
                await asyncio.shield(task)
            except CancelledError:
                await task
                raise


class FileConnection(StorageConnection):
    """Connection to a file storage."""

    def __init__(self, directory: Path):
        """Initialize connection.

        Parameters
        ----------
        directory : Path
            Directory holding the responses.
        """
        self.directory = directory
        self._lock = Lock()

    async def asave_response(self, request: Request, response: Response):
        """Save a response to the cache.

        Parameters
        ----------
        request : Request
            Resource requested.
        response : Response
            Response to save.
        """
        async with self._lock:
            try:
                # file i/o would otherwise block the event loop and all requests in flight
                await asyncio.to_thread(self._save_response, request, response)
            except Exception as error:
                LOGGER.warning(f"Failed to save response for {request.netloc}: {error}")

    async def aget_response(self, request: Request) -> Response | None:
        """Get a cached response for a request.

        Parameters
        ----------
        request : Request
            Resource to request.

        Returns
        -------
        Response | None
            Cached response, or None if not found.
        """
        async with self._lock:
            try:
                return await asyncio.to_thread(self._get_response, request)
            except Exception as error:
                # e.g. a corrupt file, which is treated like a cache miss
                LOGGER.warning(f"Failed to get response for {request.netloc}: {error}")

        return None

    def _build_filepath(self, request: Request) -> Path:
        """Return the path of the file holding the cached response for a request."""
        return self.directory / f"{request.sha256()}.msgpack"

    def _save_response(self, request: Request, response: Response):
        """Write a response to its file."""
        import msgpack

        with self._build_filepath(request).open("wb") as f:
            msgpack.dump(
                {
                    "url": response.url,
                    "headers": response.headers,
                    "status": response.status,
                    "ok": response.ok,
                    "reason": response.reason,
                    "content": response.content,
                    "encoding": response.encoding,
                },
                f,
            )

    def _get_response(self, request: Request) -> Response | None:
        """Read a response from its file."""
        import msgpack

        filepath = self._build_filepath(request)

        if not filepath.exists():
            return None

        with filepath.open("rb") as f:
            data = msgpack.load(f)

        return Response(
            ok=bool(data["ok"]),
            status=data["status"],
            reason=data["reason"],
            url=data["url"],
            content=data["content"],
            encoding=data["encoding"],
            headers=data["headers"],
            is_cached=True,
        )


class FileStorage(Storage):
    """File storage for HTTP responses."""

    def __init__(self, directory: Path | None = None):
        """Initialize storage.

        Parameters
        ----------
        directory : Path | None, optional
            Directory holding the responses, by default `.mure-cache` in the current
            working directory.
        """
        if not importlib.util.find_spec("msgpack"):
            raise ImportError("Install mure with the `msgpack` extra dependencies")

        self.directory = directory or Path.cwd() / ".mure-cache"

    @asynccontextmanager
    async def aopen(self) -> AsyncGenerator[FileConnection]:
        """Open a connection to the directory, creating it if necessary.

        Yields
        ------
        FileConnection
            Connection to the directory.
        """
        self.directory.mkdir(parents=True, exist_ok=True)
        yield FileConnection(self.directory)


class MemoryConnection(StorageConnection):
    """Connection to a memory storage."""

    def __init__(self, memory: dict[str, Response]):
        """Initialize connection.

        Parameters
        ----------
        memory : dict[str, Response]
            Responses by the hash of their request, shared with the storage.
        """
        self._memory = memory

    async def asave_response(self, request: Request, response: Response):
        """Save a response to the cache.

        Parameters
        ----------
        request : Request
            Resource requested.
        response : Response
            Response to save.
        """
        # a copy, so that consumers cannot alter what is cached
        self._memory[request.sha256()] = Response(
            ok=response.ok,
            status=response.status,
            reason=response.reason,
            url=response.url,
            content=response.content,
            encoding=response.encoding,
            headers=dict(response.headers.items()),
            is_cached=True,
        )

    async def aget_response(self, request: Request) -> Response | None:
        """Get a cached response for a request.

        Parameters
        ----------
        request : Request
            Resource to request.

        Returns
        -------
        Response | None
            Cached response, or None if not found.
        """
        if response := self._memory.get(request.sha256()):
            return response

        return None


class MemoryStorage(Storage):
    """Memory storage for HTTP responses, living as long as the storage object."""

    def __init__(self):
        """Initialize storage."""
        self._memory: dict[str, Response] = {}

    @asynccontextmanager
    async def aopen(self) -> AsyncGenerator[MemoryConnection]:
        """Open a connection to the memory.

        Yields
        ------
        MemoryConnection
            Connection to the memory.
        """
        yield MemoryConnection(self._memory)
