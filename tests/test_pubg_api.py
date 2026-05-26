import unittest
from typing import Any

import pubg_api


class FakePubgApi(pubg_api.PubgApiMixin):
    def __init__(self, results: list[dict[str, Any] | None], error_kind: str) -> None:
        self.results = results
        self.error_kind = error_kind
        self.calls = 0
        self.cached_stats: dict[str, Any] | None = None
        self.cached_failure: dict[str, Any] | None = None
        self.pubg_api_last_error: dict[str, Any] = {}

    def get_cached_stats(self, player: str, platform: str = "steam", full: bool = True) -> dict[str, Any] | None:
        return self.cached_stats

    def get_cached_stats_failure(self, player: str, platform: str = "steam", full: bool = True) -> dict[str, Any] | None:
        return self.cached_failure

    def cache_stats(self, player: str, platform: str, stats: dict[str, Any], full: bool) -> None:
        self.cached_stats = stats.copy()

    def cache_stats_failure(self, player: str, platform: str, full: bool, failure: dict[str, Any]) -> None:
        self.cached_failure = failure.copy()

    def cache_recent_killers_from_stats(self, player: str, platform: str, stats: dict[str, Any]) -> None:
        return None

    def get_mapping(self, value: object) -> dict[str, Any]:
        return value if isinstance(value, dict) else {}

    def set_pubg_api_error(
        self,
        kind: str,
        message: str,
        *,
        retry_after: float | None = None,
        endpoint: str = "",
    ) -> None:
        self.pubg_api_last_error = {"kind": kind, "message": message, "endpoint": endpoint}

    def should_skip_pubg_api_request(self) -> bool:
        return False

    async def fetch_official_pubg_stats(
        self,
        player: str,
        platform: str = "steam",
        full: bool = True,
        progress_callback: pubg_api.PubgStatsProgressCallback | None = None,
    ) -> dict[str, Any] | None:
        self.calls += 1
        result = self.results.pop(0)
        if result is None:
            self.set_pubg_api_error(self.error_kind, "temporary failure", endpoint="players")
        return result


class PubgApiSafeFetchTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        self.original_retry_delay = pubg_api.PUBG_STATS_TRANSIENT_RETRY_DELAY_SECONDS
        pubg_api.PUBG_STATS_TRANSIENT_RETRY_DELAY_SECONDS = 0

    async def asyncTearDown(self) -> None:
        pubg_api.PUBG_STATS_TRANSIENT_RETRY_DELAY_SECONDS = self.original_retry_delay

    async def test_safe_fetch_retries_transient_stats_failure(self) -> None:
        stats = {"source": "pubg_api", "player": {"username": "PlayerOne"}}
        client = FakePubgApi([None, stats], "transport")

        result = await client.safe_fetch_pubg_stats("PlayerOne", full=True)

        self.assertEqual(result, stats)
        self.assertEqual(client.calls, 2)
        self.assertEqual(client.cached_stats, stats)
        self.assertIsNone(client.cached_failure)

    async def test_safe_fetch_does_not_retry_not_found(self) -> None:
        client = FakePubgApi([None], "not_found")

        result = await client.safe_fetch_pubg_stats("MissingPlayer", full=True)

        self.assertIsNone(result)
        self.assertEqual(client.calls, 1)
        self.assertEqual(client.cached_failure["kind"], "not_found")


if __name__ == "__main__":
    unittest.main()
