from dataclasses import dataclass
from http import HTTPStatus

from mure.cache.storage import Storage


@dataclass(frozen=True)
class CacheConfig:
    """Configuration for the cache."""

    storage: Storage
    status_codes: frozenset[HTTPStatus] | None = None
