import asyncio
import importlib.util
import os
import tempfile
from abc import ABC, abstractmethod
from asyncio import Lock
from pathlib import Path

import orjson

from mure.logging import Logger
from mure.models import Request, Response

LOGGER = Logger(__name__)


class Storage(ABC):
    """Abstract storage class."""

    @abstractmethod
    async def asetup(self):
        """Set up the the storage."""

    @abstractmethod
    async def acleanup(self):
        """Clean up the storage."""

    @property
    @abstractmethod
    def exists(self) -> bool:
        """Check if the storage exists.

        Returns
        -------
        bool
            Whether the storage exists.
        """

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


class SQLiteStorage(Storage):
    """SQLite storage for HTTP responses."""

    def __init__(self):
        """Initialize storage."""
        if not importlib.util.find_spec("databank"):
            raise ImportError("Install mure with the `sqlite` extra dependencies")

        from databank import AsyncDatabase
        from databank.query import QueryCollection

        self.filepath = Path.cwd() / ".mure-cache.sqlite"

        self._db = AsyncDatabase(f"sqlite+aiosqlite:///{self.filepath}")
        self._queries = QueryCollection.from_file(Path(__file__).parent / "queries.sql")
        self._lock = Lock()

    @property
    def exists(self) -> bool:
        """Check if the storage exists.

        Returns
        -------
        bool
            Whether the storage exists.
        """
        return self.filepath.exists()

    async def asetup(self):
        """Set up the table for the storage."""
        async with self._lock:
            await self._db.aexecute(self._queries["create_table"])

    async def acleanup(self):
        """Close the database connection."""
        async with self._lock:
            await self._db.aclose()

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
                LOGGER.warning(f"Failed to save response for {request.url}: {error}")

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
                    )
            except Exception as error:
                LOGGER.warning(f"Failed to get response for {request.url}: {error}")

        return None


class MemoryStorage(Storage):
    """Memory storage for HTTP responses."""

    def __init__(self):
        """Initialize storage."""
        self._memory: dict[str, Response] = {}
        self._lock = Lock()

    @property
    def exists(self) -> bool:
        """Check if the storage exists.

        Returns
        -------
        bool
            Whether the storage exists.
        """
        return True

    async def asetup(self):
        """Nothing to set up."""

    async def acleanup(self):
        """Nothing to clean up."""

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
            self._memory[request.sha256()] = response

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
            return self._memory.get(request.sha256(), None)


class FileStorage(Storage):
    """File storage for HTTP responses."""

    def __init__(self):
        """Initialize storage."""
        if not importlib.util.find_spec("msgpack"):
            raise ImportError("Install mure with the `msgpack` extra dependencies")

        self.directory = Path.cwd() / ".mure-cache"
        self._lock = Lock()

    @property
    def exists(self) -> bool:
        """Check if the storage exists.

        Returns
        -------
        bool
            Whether the storage exists.
        """
        return self.directory.exists()

    async def asetup(self):
        """Set up the file storage."""
        self.directory.mkdir(parents=True, exist_ok=True)

    async def acleanup(self):
        """Nothing to clean up."""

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
                # file I/O would otherwise block the event loop and all requests in flight
                await asyncio.to_thread(self._save_response, request, response)
            except Exception as error:
                LOGGER.warning(f"Failed to save response for {request.url}: {error}")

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
                LOGGER.warning(f"Failed to get response for {request.url}: {error}")

        return None

    def _build_filepath(self, request: Request) -> Path:
        """Return the path of the file holding the cached response for a request."""
        return self.directory / f"{request.sha256()}.msgpack"

    def _save_response(self, request: Request, response: Response):
        """Write a response to its file."""
        import msgpack

        filepath = self._build_filepath(request)

        # write to a temporary file first and move it into place afterwards, so that an
        # interrupted write can never leave a truncated file behind
        with tempfile.NamedTemporaryFile(
            "wb",
            dir=self.directory,
            prefix=f".{filepath.stem}-",
            suffix=".tmp",
            delete=False,
        ) as f:
            try:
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
            except BaseException:
                f.close()
                Path(f.name).unlink(missing_ok=True)
                raise

        os.replace(f.name, filepath)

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
        )
