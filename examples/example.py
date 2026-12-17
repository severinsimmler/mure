from http import HTTPStatus

import mure
from mure.cache.config import CacheConfig
from mure.cache.storage import SQLiteStorage
from mure.iterator import LOGGER
from mure.models import Resource

LOGGER.set_level("DEBUG")


resources: list[Resource] = [
    {"url": "https://google.com"},
    {"url": "https://youtube.com"},
    {"url": "https://facebook.com"},
    {"url": "https://instagram.com"},
    {"url": "https://wikipedia.org"},
    {"url": "https://wikidata.org"},
    {"url": "https://whatsapp.com"},
]

# cache in a local sqlite db, but only http 200 responses
cache = CacheConfig(storage=SQLiteStorage(), status_codes=frozenset({HTTPStatus.OK}))

print("START FIRST RUN")
for i, response in enumerate(mure.get(resources, batch_size=5, cache=cache)):
    LOGGER.info(f"Received response {i} from {response.url}: {response.status}")

print("\nSTART SECOND RUN")
# super fast, because responses are cached
for i, response in enumerate(mure.get(resources, batch_size=5, cache=cache)):
    LOGGER.info(f"Received response {i} from {response.url}: {response.status}")
