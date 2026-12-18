from dataclasses import dataclass
from http import HTTPStatus

from mure.cache.storage import Storage

# frozensets to use for convenience
INFORMATIONAL_STATUS_CODES = frozenset(status for status in HTTPStatus if status.is_informational)
SUCCESS_STATUS_CODES = frozenset(status for status in HTTPStatus if status.is_success)
REDIRECTION_STATUS_CODES = frozenset(status for status in HTTPStatus if status.is_redirection)
CLIENT_ERROR_STATUS_CODES = frozenset(status for status in HTTPStatus if status.is_client_error)
SERVER_ERROR_STATUS_CODES = frozenset(status for status in HTTPStatus if status.is_server_error)


@dataclass(frozen=True)
class CacheConfig:
    """Configuration for the cache."""

    storage: Storage
    status_codes: frozenset[HTTPStatus] | None = None
