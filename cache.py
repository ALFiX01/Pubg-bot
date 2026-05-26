import datetime as dt
from typing import Any

from models import parse_iso_datetime, utc_now


def is_ttl_cache_fresh(cached_at: str, max_age: dt.timedelta) -> bool:
    parsed = parse_iso_datetime(cached_at)
    if parsed is None:
        return False
    return parsed + max_age > utc_now()


def trim_cache(cache: dict[str, Any], max_items: int) -> None:
    while len(cache) > max_items:
        oldest_key = next(iter(cache), None)
        if oldest_key is None:
            return
        cache.pop(oldest_key, None)
