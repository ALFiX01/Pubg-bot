import email.utils
import datetime as dt
import asyncio
import json
import logging
import random
import re
from contextlib import suppress
from typing import Any, Awaitable, Callable
from urllib.parse import urlsplit, urlunsplit

import aiohttp

from constants import *
from models import PubgBanStatus, PubgHttpResponse, PubgMatchResource, PubgRecentKiller, parse_iso_datetime, utc_now

PubgStatsProgressCallback = Callable[[str], Awaitable[None]]


def get_retry_after_delay(value: str | None) -> float | None:
    if value is None or not value.strip():
        return None

    value = value.strip()
    try:
        return max(0.0, float(value))
    except ValueError:
        pass

    try:
        parsed_date = email.utils.parsedate_to_datetime(value)
    except (TypeError, ValueError):
        return None
    if parsed_date is None:
        return None
    if parsed_date.tzinfo is None:
        parsed_date = parsed_date.replace(tzinfo=dt.UTC)
    return max(0.0, (parsed_date.astimezone(dt.UTC) - utc_now()).total_seconds())


def build_retry_delay(attempt: int, response: aiohttp.ClientResponse | None = None) -> float:
    retry_after = get_retry_after_delay(response.headers.get("Retry-After") if response is not None else None)
    if retry_after is not None:
        return min(retry_after, PUBG_HTTP_TOTAL_TIMEOUT_SECONDS)
    base_delay = 0.5 * (2**attempt)
    jitter = random.uniform(0.05, 0.25)
    return base_delay + jitter


def safe_log_url(url: str) -> str:
    parts = urlsplit(url)
    return urlunsplit((parts.scheme, parts.netloc, parts.path, "", ""))


def build_pubglooker_profile_url(player: str) -> str:
    from urllib.parse import quote

    return f"{PUBG_LOOKER_PLAYER_URL}/{quote(player.strip(), safe='')}"


def build_official_pubg_headers() -> dict[str, str]:
    return {
        "Authorization": f"Bearer {PUBG_OFFICIAL_API_KEY or ''}",
        "Accept": "application/vnd.api+json",
    }


__all__ = [
    "build_official_pubg_headers",
    "build_pubglooker_profile_url",
    "build_retry_delay",
    "get_retry_after_delay",
    "safe_log_url",
]


class PubgApiMixin:
    def should_retry_pubg_stats_failure(self) -> bool:
        error = getattr(self, "pubg_api_last_error", {})
        if not isinstance(error, dict):
            return False

        kind = str(error.get("kind") or "").strip()
        if kind not in {"transport", "bad_response"}:
            return False
        return not self.should_skip_pubg_api_request()

    async def fetch_official_pubg_json(
        self,
        platform: str,
        endpoint: str,
        params: dict[str, str] | None = None,
    ) -> dict[str, Any] | None:
        if not PUBG_OFFICIAL_API_KEY:
            self.set_pubg_api_error(
                "missing_key",
                "Официальный PUBG API ключ не настроен. Укажите `PUBG_API_KEY` или `PUBG_OFFICIAL_API_KEY`.",
                endpoint=endpoint,
            )
            return None
        if self.should_skip_pubg_api_request():
            return None

        url = f"{PUBG_OFFICIAL_API_BASE_URL}/shards/{platform}/{endpoint.lstrip('/')}"
        async with self.pubg_api_semaphore:
            await self.wait_for_pubg_api_rate_limit()
            response = await self.request_json(
                url,
                params=params,
                headers=self.build_official_pubg_headers(),
                expected_statuses={401, 403, 404, 429},
                content_type=None,
            )
        if response.status == 404:
            self.set_pubg_api_error(
                "not_found",
                "Официальный PUBG API не нашёл нужные данные по игроку или матчу.",
                endpoint=endpoint,
            )
            return None
        if response.status == 429:
            retry_after = self.get_retry_after_delay(response.headers.get("Retry-After"))
            logging.warning(
                "PUBG API rate limit: endpoint=%s remaining=%s reset=%s",
                endpoint,
                response.headers.get("X-RateLimit-Remaining", ""),
                response.headers.get("X-RateLimit-Reset", ""),
            )
            self.set_pubg_api_error(
                "rate_limited",
                "Официальный PUBG API временно ограничил запросы бота.",
                retry_after=retry_after or 30,
                endpoint=endpoint,
            )
            return None
        if response.status in {401, 403}:
            logging.warning("PUBG API отклонил ключ: status=%s endpoint=%s", response.status, endpoint)
            self.set_pubg_api_error(
                "auth",
                "Официальный PUBG API отклонил ключ доступа. Проверьте `PUBG_API_KEY`.",
                endpoint=endpoint,
            )
            return None

        data = response.data
        if isinstance(data, dict):
            self.clear_pubg_api_error()
            return data
        self.set_pubg_api_error(
            "bad_response",
            "Официальный PUBG API вернул ответ в неожиданном формате.",
            endpoint=endpoint,
        )
        return None

    def get_pubg_api_player_data(self, player_payload: dict[str, Any]) -> dict[str, Any]:
        data = player_payload.get("data")
        if isinstance(data, list) and data:
            first_player = data[0]
            return first_player if isinstance(first_player, dict) else {}
        if isinstance(data, dict):
            return data
        return {}

    async def fetch_pubg_api_player(self, player: str, platform: str = "steam") -> dict[str, Any] | None:
        payload = await self.fetch_official_pubg_json(
            platform,
            "players",
            {"filter[playerNames]": player},
        )
        if payload is None:
            return None

        player_data = self.get_pubg_api_player_data(payload)
        if not player_data:
            self.set_pubg_api_error(
                "not_found",
                f"Игрок `{player}` не найден в официальном PUBG API на платформе `{platform}`.",
                endpoint="players",
            )
            return None
        return player_data

    def pubg_season_sort_number(self, season_id: str) -> int:
        match = re.search(r"(\d+)$", season_id)
        return int(match.group(1)) if match else -1

    async def get_recent_pubg_season_ids(self, platform: str = "steam") -> list[str]:
        cached = self.season_list_cache.get(platform)
        if cached is not None:
            season_ids, cached_at = cached
            parsed = parse_iso_datetime(cached_at)
            if parsed is not None and parsed + dt.timedelta(hours=12) > utc_now():
                return season_ids

        payload = await self.fetch_official_pubg_json(platform, "seasons")
        data = payload.get("data") if payload else None
        if not isinstance(data, list):
            return []

        season_ids = []
        current_season_id = ""
        for raw_season in data:
            season = self.get_mapping(raw_season)
            season_id = season.get("id")
            attributes = self.get_mapping(season.get("attributes"))
            if not isinstance(season_id, str) or not season_id:
                continue
            season_ids.append(season_id)
            if attributes.get("isCurrentSeason") is True:
                current_season_id = season_id

        season_ids = sorted(set(season_ids), key=self.pubg_season_sort_number, reverse=True)
        if current_season_id in season_ids:
            season_ids.remove(current_season_id)
            season_ids.insert(0, current_season_id)

        self.season_list_cache[platform] = (season_ids, self.utc_now_iso())
        return season_ids

    async def get_current_pubg_season_id(self, platform: str = "steam") -> str | None:
        cached = self.season_cache.get(platform)
        now_iso = self.utc_now_iso()
        if cached is not None:
            season_id, cached_at = cached
            parsed = parse_iso_datetime(cached_at)
            if parsed is not None and parsed + dt.timedelta(hours=12) > utc_now():
                return season_id

        season_ids = await self.get_recent_pubg_season_ids(platform)
        if not season_ids:
            return None

        season_id = season_ids[0]
        self.season_cache[platform] = (season_id, now_iso)
        return season_id

    def sum_pubg_stat(self, game_mode_stats: dict[str, Any], key: str) -> float:
        total = 0.0
        for value in game_mode_stats.values():
            mode_stats = self.get_mapping(value)
            number = self.to_float(mode_stats.get(key))
            if number is not None:
                total += number
        return total

    def choose_best_pubg_mode_stats(self, game_mode_stats: dict[str, Any]) -> dict[str, Any]:
        best_mode = ""
        best_stats: dict[str, Any] = {}
        best_rounds = -1.0
        for mode, value in game_mode_stats.items():
            mode_stats = self.get_mapping(value)
            rounds = self.to_float(mode_stats.get("roundsPlayed") or mode_stats.get("rounds_played")) or 0
            if rounds > best_rounds:
                best_mode = str(mode)
                best_stats = mode_stats
                best_rounds = rounds

        if best_mode:
            best_stats = best_stats.copy()
            best_stats["game_mode"] = best_mode
        return best_stats

    def normalize_pubg_ratio(self, value: object) -> float | None:
        number = self.to_float(value)
        if number is None:
            return None
        return number * 100 if 0 <= number <= 1 else number

    def format_official_pubg_tier(self, value: object) -> str:
        if isinstance(value, dict):
            tier = value.get("tier") or value.get("name") or value.get("title")
            sub_tier = value.get("subTier") or value.get("sub_tier")
            if tier and sub_tier:
                return f"{tier} {sub_tier}"
            return str(tier or sub_tier or "—")
        if isinstance(value, str) and value.strip():
            return value.strip()
        return "—"

    def convert_pubg_mode_stats(self, mode_stats: dict[str, Any]) -> dict[str, Any]:
        rounds = self.to_float(mode_stats.get("roundsPlayed") or mode_stats.get("rounds_played")) or 0
        wins = self.to_float(mode_stats.get("wins")) or 0
        kills = self.to_float(mode_stats.get("kills")) or 0
        assists = self.to_float(mode_stats.get("assists")) or 0
        damage = self.to_float(mode_stats.get("damageDealt") or mode_stats.get("damage_dealt")) or 0
        deaths = max(1.0, rounds - wins)
        return {
            "game_mode": mode_stats.get("game_mode") or "—",
            "tier": self.format_official_pubg_tier(mode_stats.get("currentTier") or mode_stats.get("tier")),
            "best_tier": self.format_official_pubg_tier(mode_stats.get("bestTier") or mode_stats.get("best_tier")),
            "rank_points": mode_stats.get("currentRankPoint")
            or mode_stats.get("rankPoints")
            or mode_stats.get("rank_points")
            or mode_stats.get("bestRankPoint"),
            "best_rank_points": mode_stats.get("bestRankPoint") or mode_stats.get("best_rank_points"),
            "rounds_played": rounds,
            "wins": wins,
            "win_rate": self.normalize_pubg_ratio(mode_stats.get("winRatio")) or (wins / rounds * 100 if rounds else None),
            "top10_ratio": self.normalize_pubg_ratio(mode_stats.get("top10Ratio") or mode_stats.get("top10_ratio")),
            "avg_rank": mode_stats.get("avgRank") or mode_stats.get("avg_rank"),
            "avg_survival_time": mode_stats.get("avgSurvivalTime") or mode_stats.get("avg_survival_time"),
            "kills": kills,
            "assists": assists,
            "kda": (kills + assists) / deaths,
            "avg_damage": damage / rounds if rounds else None,
            "damage_dealt": damage,
            "dbnos": mode_stats.get("dBNOs") or mode_stats.get("dbnos"),
            "headshot_kills": mode_stats.get("headshotKills") or mode_stats.get("headshot_kills"),
            "team_kills": mode_stats.get("teamKills") or mode_stats.get("team_kills"),
            "suicides": mode_stats.get("suicides"),
        }

    def convert_pubg_lifetime_stats(self, lifetime_payload: dict[str, Any]) -> dict[str, Any]:
        data = self.get_mapping(lifetime_payload.get("data"))
        attributes = self.get_mapping(data.get("attributes"))
        game_mode_stats = self.get_mapping(attributes.get("gameModeStats"))
        totals = {
            "roundsPlayed": 0.0,
            "wins": 0.0,
            "top10s": 0.0,
            "kills": 0.0,
            "assists": 0.0,
            "damageDealt": 0.0,
            "dBNOs": 0.0,
            "headshotKills": 0.0,
            "revives": 0.0,
            "boosts": 0.0,
            "heals": 0.0,
            "timeSurvived": 0.0,
            "rideDistance": 0.0,
            "walkDistance": 0.0,
            "teamKills": 0.0,
            "suicides": 0.0,
        }
        longest_kill = 0.0
        for value in game_mode_stats.values():
            mode_stats = self.get_mapping(value)
            for key in totals:
                totals[key] += self.to_float(mode_stats.get(key)) or 0
            longest_kill = max(longest_kill, self.to_float(mode_stats.get("longestKill")) or 0)

        rounds = totals["roundsPlayed"]
        wins = totals["wins"]
        kills = totals["kills"]
        assists = totals["assists"]
        damage = totals["damageDealt"]
        deaths = max(1.0, rounds - wins)
        return {
            "rounds_played": rounds,
            "wins": wins,
            "win_rate": wins / rounds * 100 if rounds else None,
            "top10s": totals["top10s"],
            "kills": kills,
            "assists": assists,
            "kda": (kills + assists) / deaths,
            "deaths": deaths,
            "avg_damage": damage / rounds if rounds else None,
            "damage_dealt": damage,
            "dbnos": totals["dBNOs"],
            "headshot_kills": totals["headshotKills"],
            "revives": totals["revives"],
            "boosts": totals["boosts"],
            "heals": totals["heals"],
            "longest_kill": longest_kill,
            "time_survived": totals["timeSurvived"],
            "ride_distance": totals["rideDistance"],
            "walk_distance": totals["walkDistance"],
            "team_kills": totals["teamKills"],
            "suicides": totals["suicides"],
        }

    def convert_pubg_survival_mastery(self, mastery_payload: dict[str, Any]) -> dict[str, Any]:
        data = self.get_mapping(mastery_payload.get("data"))
        attributes = self.get_mapping(data.get("attributes"))
        return {
            "level": attributes.get("level"),
            "tier": attributes.get("tier"),
            "xp": attributes.get("xp"),
            "total_matches_played": attributes.get("totalMatchesPlayed")
            or attributes.get("total_matches_played"),
        }

    async def fetch_pubg_clan(self, clan_id: str, platform: str = "steam") -> dict[str, Any] | None:
        if not clan_id:
            return None

        payload = await self.fetch_official_pubg_json(platform, f"clans/{clan_id}")
        data = self.get_mapping(payload.get("data") if payload else None)
        attributes = self.get_mapping(data.get("attributes"))
        if not attributes:
            return None

        return {
            "id": data.get("id") or clan_id,
            "name": attributes.get("clanName"),
            "tag": attributes.get("clanTag"),
            "level": attributes.get("clanLevel"),
            "member_count": attributes.get("clanMemberCount"),
        }

    async def fetch_ranked_season_stats(
        self,
        platform: str,
        account_id: str,
        season_id: str,
    ) -> dict[str, Any] | None:
        cache_key = f"{platform}:{account_id}:{season_id}"
        cached = self.ranked_season_cache.get(cache_key)
        if cached is not None:
            stats, cached_at = cached
            if self.is_ttl_cache_fresh(cached_at, dt.timedelta(hours=12)):
                return stats.copy() if stats is not None else None
            self.ranked_season_cache.pop(cache_key, None)

        ranked_payload = await self.fetch_official_pubg_json(
            platform,
            f"players/{account_id}/seasons/{season_id}/ranked",
        )
        ranked_data = self.get_mapping(ranked_payload.get("data") if ranked_payload else None)
        ranked_attributes = self.get_mapping(ranked_data.get("attributes"))
        ranked_modes = self.get_mapping(ranked_attributes.get("rankedGameModeStats"))
        if not ranked_modes:
            ranked_modes = self.get_mapping(ranked_attributes.get("gameModeStats"))

        best_ranked = self.choose_best_pubg_mode_stats(ranked_modes)
        if not best_ranked:
            self.ranked_season_cache[cache_key] = (None, self.utc_now_iso())
            self.trim_cache(self.ranked_season_cache, PUBG_STATS_CACHE_MAX_ITEMS)
            return None

        stats = self.convert_pubg_mode_stats(best_ranked)
        stats["season_id"] = season_id
        stats["season_display_name"] = self.format_official_pubg_season_label(season_id)
        self.ranked_season_cache[cache_key] = (stats.copy(), self.utc_now_iso())
        self.trim_cache(self.ranked_season_cache, PUBG_STATS_CACHE_MAX_ITEMS)
        return stats

    async def fetch_pubg_telemetry(self, telemetry_url: str) -> list[Any]:
        headers = {
            "Accept": "application/vnd.api+json,application/json",
            "Accept-Encoding": "gzip",
        }
        async with self.pubg_api_semaphore:
            await self.wait_for_pubg_api_rate_limit()
            response = await self.request_json(
                telemetry_url,
                headers=headers,
                expected_statuses={403, 404, 429},
                content_type=None,
            )
        if response.status in {403, 404, 429}:
            logging.warning("PUBG telemetry недоступна: status=%s url=%s", response.status, self.safe_log_url(telemetry_url))
            return []
        data = response.data
        return data if isinstance(data, list) else []

    def build_match_summary_cache_key(self, platform: str, player_account_id: str, match_id: str) -> str:
        return f"{platform}:{player_account_id}:{match_id}"

    def is_match_cache_fresh(self, cached_at: str) -> bool:
        return self.is_ttl_cache_fresh(cached_at, dt.timedelta(hours=PUBG_MATCH_CACHE_TTL_HOURS))

    def build_match_resource_cache_key(self, platform: str, match_id: str) -> str:
        return f"{platform}:{match_id}"

    def get_cached_match_resource(self, platform: str, match_id: str) -> PubgMatchResource | None:
        cache_key = self.build_match_resource_cache_key(platform, match_id)
        cached = self.match_resource_cache.get(cache_key)
        if cached is None:
            return None

        resource, cached_at = cached
        if not self.is_match_cache_fresh(cached_at):
            self.match_resource_cache.pop(cache_key, None)
            return None
        return {
            "match_payload": dict(resource["match_payload"]),
            "telemetry_events": list(resource["telemetry_events"]),
        }

    def cache_match_resource(self, platform: str, match_id: str, resource: PubgMatchResource) -> None:
        cache_key = self.build_match_resource_cache_key(platform, match_id)
        self.match_resource_cache[cache_key] = (
            {
                "match_payload": dict(resource["match_payload"]),
                "telemetry_events": list(resource["telemetry_events"]),
            },
            self.utc_now_iso(),
        )
        self.trim_cache(self.match_resource_cache, PUBG_MATCH_CACHE_MAX_ITEMS)

    async def fetch_match_resource(self, platform: str, match_id: str) -> PubgMatchResource | None:
        cached_resource = self.get_cached_match_resource(platform, match_id)
        if cached_resource is not None:
            return cached_resource

        match_payload = await self.fetch_official_pubg_json(platform, f"matches/{match_id}")
        if match_payload is None:
            return None

        telemetry_url = self.get_match_telemetry_url(match_payload)
        telemetry_events = await self.fetch_pubg_telemetry(telemetry_url) if telemetry_url else []
        resource: PubgMatchResource = {
            "match_payload": match_payload,
            "telemetry_events": telemetry_events,
        }
        self.cache_match_resource(platform, match_id, resource)
        return resource

    def get_cached_match_summary(
        self,
        platform: str,
        player_account_id: str,
        match_id: str,
    ) -> dict[str, Any] | None:
        cache_key = self.build_match_summary_cache_key(platform, player_account_id, match_id)
        cached = self.match_summary_cache.get(cache_key)
        if cached is None:
            return None

        summary, cached_at = cached
        if not self.is_match_cache_fresh(cached_at):
            self.match_summary_cache.pop(cache_key, None)
            return None
        return summary.copy()

    def cache_match_summary(
        self,
        platform: str,
        player_account_id: str,
        match_id: str,
        summary: dict[str, Any],
    ) -> None:
        cache_key = self.build_match_summary_cache_key(platform, player_account_id, match_id)
        self.match_summary_cache[cache_key] = (summary.copy(), self.utc_now_iso())
        self.trim_cache(self.match_summary_cache, PUBG_MATCH_CACHE_MAX_ITEMS)

    def get_character_account_id(self, value: object) -> str:
        character = self.get_mapping(value)
        account_id = character.get("accountId") or character.get("account_id")
        return account_id if isinstance(account_id, str) else ""

    def get_character_name(self, value: object) -> str:
        character = self.get_mapping(value)
        name = character.get("name")
        return str(name) if name else ""

    def find_included_item(self, included: list[Any], item_type: str, item_id: str) -> dict[str, Any]:
        for raw_item in included:
            item = self.get_mapping(raw_item)
            if item.get("type") == item_type and item.get("id") == item_id:
                return item
        return {}

    def get_match_telemetry_url(self, match_payload: dict[str, Any]) -> str | None:
        data = self.get_mapping(match_payload.get("data"))
        relationships = self.get_mapping(data.get("relationships"))
        assets = self.get_mapping(relationships.get("assets"))
        asset_refs = self.get_sequence(assets.get("data"))
        included = self.get_sequence(match_payload.get("included"))
        for raw_ref in asset_refs:
            asset_ref = self.get_mapping(raw_ref)
            asset_id = asset_ref.get("id")
            if not isinstance(asset_id, str):
                continue
            asset = self.find_included_item(included, "asset", asset_id)
            attributes = self.get_mapping(asset.get("attributes"))
            url = attributes.get("URL")
            if isinstance(url, str) and url:
                return url
        return None

    def build_roster_lookup(self, match_payload: dict[str, Any]) -> tuple[dict[str, str], dict[str, dict[str, Any]]]:
        included = self.get_sequence(match_payload.get("included"))
        participant_to_roster: dict[str, str] = {}
        rosters: dict[str, dict[str, Any]] = {}
        for raw_item in included:
            item = self.get_mapping(raw_item)
            if item.get("type") != "roster":
                continue
            roster_id = str(item.get("id") or "")
            if not roster_id:
                continue
            attributes = self.get_mapping(item.get("attributes"))
            stats = self.get_mapping(attributes.get("stats"))
            relationships = self.get_mapping(item.get("relationships"))
            participants = self.get_mapping(relationships.get("participants"))
            participant_refs = self.get_sequence(participants.get("data"))
            participant_ids = []
            for raw_ref in participant_refs:
                ref = self.get_mapping(raw_ref)
                participant_id = str(ref.get("id") or "")
                if participant_id:
                    participant_ids.append(participant_id)
                    participant_to_roster[participant_id] = roster_id
            rosters[roster_id] = {
                "rank": stats.get("rank"),
                "team_id": stats.get("teamId"),
                "participant_ids": participant_ids,
            }
        return participant_to_roster, rosters

    def parse_match_summary(
        self,
        match_payload: dict[str, Any],
        player_account_id: str,
        telemetry_events: list[Any],
    ) -> dict[str, Any] | None:
        data = self.get_mapping(match_payload.get("data"))
        attributes = self.get_mapping(data.get("attributes"))
        included = self.get_sequence(match_payload.get("included"))
        participant_to_roster, rosters = self.build_roster_lookup(match_payload)
        player_participant_id = ""
        player_stats: dict[str, Any] = {}
        teammate_names: list[str] = []
        roster_id = ""

        for raw_item in included:
            item = self.get_mapping(raw_item)
            if item.get("type") != "participant":
                continue
            participant_attributes = self.get_mapping(item.get("attributes"))
            stats = self.get_mapping(participant_attributes.get("stats"))
            if stats.get("playerId") == player_account_id:
                player_participant_id = str(item.get("id") or "")
                player_stats = stats
                roster_id = participant_to_roster.get(player_participant_id, "")
                break

        if not player_stats:
            return None

        if roster_id:
            roster = rosters.get(roster_id, {})
            teammate_ids = set(self.get_sequence(roster.get("participant_ids")))
            for raw_item in included:
                item = self.get_mapping(raw_item)
                if item.get("type") != "participant" or str(item.get("id") or "") not in teammate_ids:
                    continue
                participant_attributes = self.get_mapping(item.get("attributes"))
                stats = self.get_mapping(participant_attributes.get("stats"))
                if stats.get("playerId") != player_account_id and stats.get("name"):
                    teammate_names.append(str(stats.get("name")))

        telemetry_stats = self.analyze_pubg_telemetry(telemetry_events, player_account_id)
        map_name = self.clean_map_name(attributes.get("mapName"))
        if not self.is_supported_map_name(map_name):
            return None
        return {
            "id": data.get("id"),
            "created_at": attributes.get("createdAt"),
            "duration": attributes.get("duration"),
            "game_mode": attributes.get("gameMode"),
            "map_name": map_name,
            "is_custom": attributes.get("isCustomMatch"),
            "shard_id": attributes.get("shardId"),
            "placement": player_stats.get("winPlace"),
            "kills": player_stats.get("kills"),
            "assists": player_stats.get("assists"),
            "dbnos": player_stats.get("DBNOs"),
            "damage_dealt": player_stats.get("damageDealt"),
            "headshot_kills": player_stats.get("headshotKills"),
            "longest_kill": player_stats.get("longestKill"),
            "time_survived": player_stats.get("timeSurvived"),
            "death_type": player_stats.get("deathType"),
            "walk_distance": player_stats.get("walkDistance"),
            "ride_distance": player_stats.get("rideDistance"),
            "swim_distance": player_stats.get("swimDistance"),
            "weapons_acquired": player_stats.get("weaponsAcquired"),
            "team_kills": player_stats.get("teamKills"),
            "teammates": teammate_names,
            "telemetry": telemetry_stats,
        }

    def analyze_pubg_telemetry(self, events: list[Any], player_account_id: str) -> dict[str, Any]:
        stats: dict[str, Any] = {
            "damage_dealt": 0.0,
            "damage_taken": 0.0,
            "knocks": 0,
            "revives": 0,
            "heals": 0,
            "boosts": 0,
            "kills_by_weapon": {},
            "damage_by_weapon": {},
            "death_by": "",
            "death_weapon": "",
        }
        kills_by_weapon: dict[str, int] = {}
        damage_by_weapon: dict[str, float] = {}

        for raw_event in events:
            event = self.get_mapping(raw_event)
            event_type = event.get("_T")
            if event_type == "LogPlayerTakeDamage":
                attacker_id = self.get_character_account_id(event.get("attacker"))
                victim_id = self.get_character_account_id(event.get("victim"))
                if attacker_id == player_account_id and victim_id != player_account_id:
                    damage = self.to_float(event.get("damage")) or 0
                    weapon = self.clean_weapon_name(event.get("damageCauserName"))
                    stats["damage_dealt"] += damage
                    damage_by_weapon[weapon] = damage_by_weapon.get(weapon, 0.0) + damage
                if victim_id == player_account_id and attacker_id != player_account_id:
                    damage = self.to_float(event.get("damage")) or 0
                    stats["damage_taken"] += damage
            elif event_type == "LogPlayerMakeGroggy":
                attacker_id = self.get_character_account_id(event.get("attacker"))
                if attacker_id == player_account_id:
                    stats["knocks"] += 1
            elif event_type == "LogPlayerRevive":
                reviver_id = self.get_character_account_id(event.get("reviver"))
                if reviver_id == player_account_id:
                    stats["revives"] += 1
            elif event_type == "LogHeal":
                character_id = self.get_character_account_id(event.get("character"))
                if character_id == player_account_id:
                    stats["heals"] += 1
            elif event_type == "LogItemUse":
                character_id = self.get_character_account_id(event.get("character"))
                if character_id != player_account_id:
                    continue
                item = self.get_mapping(event.get("item"))
                item_id = str(item.get("itemId") or "")
                if any(marker in item_id for marker in PUBG_BOOST_ITEM_MARKERS):
                    stats["boosts"] += 1
            elif event_type in {"LogPlayerKill", "LogPlayerKillV2"}:
                killer_id = self.get_character_account_id(event.get("killer")) or self.get_character_account_id(event.get("finisher"))
                victim_id = self.get_character_account_id(event.get("victim"))
                if killer_id != player_account_id and victim_id != player_account_id:
                    continue
                weapon = (
                    self.get_mapping(event.get("killerDamageInfo")).get("damageCauserName")
                    or self.get_mapping(event.get("finishDamageInfo")).get("damageCauserName")
                    or event.get("damageCauserName")
                )
                weapon_name = self.clean_weapon_name(weapon)
                if killer_id == player_account_id and victim_id != player_account_id:
                    kills_by_weapon[weapon_name] = kills_by_weapon.get(weapon_name, 0) + 1
                if victim_id == player_account_id and killer_id != player_account_id:
                    stats["death_by"] = self.get_character_name(event.get("killer")) or self.get_character_name(event.get("finisher"))
                    stats["death_weapon"] = weapon_name

        stats["kills_by_weapon"] = kills_by_weapon
        stats["damage_by_weapon"] = damage_by_weapon
        return stats

    def aggregate_recent_match_stats(self, matches: list[dict[str, Any]]) -> dict[str, Any]:
        map_stats: dict[str, dict[str, Any]] = {}
        weapon_stats: dict[str, dict[str, Any]] = {}
        teammate_stats: dict[str, dict[str, Any]] = {}

        for match in matches:
            if not self.is_supported_map_name(match.get("map_name")):
                continue
            map_name = str(match.get("map_name") or "Unknown")
            match_kills = self.to_float(match.get("kills")) or 0
            current_map = map_stats.setdefault(map_name, {"matches": 0, "wins": 0, "kills": 0.0, "damage": 0.0})
            current_map["matches"] += 1
            if self.to_float(match.get("placement")) == 1:
                current_map["wins"] += 1
            current_map["kills"] += match_kills
            current_map["damage"] += self.to_float(match.get("damage_dealt")) or 0

            telemetry = self.get_mapping(match.get("telemetry"))
            for weapon, kills in self.get_mapping(telemetry.get("kills_by_weapon")).items():
                current_weapon = weapon_stats.setdefault(str(weapon), {"kills": 0.0, "damage": 0.0, "matches": 0})
                current_weapon["kills"] += self.to_float(kills) or 0
                current_weapon["matches"] += 1
            for weapon, damage in self.get_mapping(telemetry.get("damage_by_weapon")).items():
                current_weapon = weapon_stats.setdefault(str(weapon), {"kills": 0.0, "damage": 0.0, "matches": 0})
                current_weapon["damage"] += self.to_float(damage) or 0

            for teammate in self.get_sequence(match.get("teammates")):
                name = str(teammate)
                current_teammate = teammate_stats.setdefault(name, {"match_count": 0, "kills_with": 0.0})
                current_teammate["match_count"] += 1
                current_teammate["kills_with"] += match_kills

        map_performance = []
        for map_name, item in map_stats.items():
            matches_count = self.to_float(item.get("matches")) or 0
            map_performance.append(
                {
                    "map_name": map_name,
                    "matches": matches_count,
                    "win_rate": (self.to_float(item.get("wins")) or 0) / matches_count * 100 if matches_count else None,
                    "avg_kills": (self.to_float(item.get("kills")) or 0) / matches_count if matches_count else None,
                    "avg_damage": (self.to_float(item.get("damage")) or 0) / matches_count if matches_count else None,
                }
            )

        weapon_breakdown = [
            {"weapon_id": weapon, **item}
            for weapon, item in sorted(weapon_stats.items(), key=lambda pair: self.to_float(pair[1].get("kills")) or 0, reverse=True)
        ]
        teammate_breakdown = [
            {"name": name, **item}
            for name, item in sorted(teammate_stats.items(), key=lambda pair: self.to_float(pair[1].get("match_count")) or 0, reverse=True)
        ]
        return {
            "map_performance": map_performance,
            "weapon_breakdown": weapon_breakdown,
            "teammate_stats": teammate_breakdown,
        }

    async def fetch_recent_match_analysis(
        self,
        platform: str,
        player_account_id: str,
        match_ids: list[str],
        match_limit: int = PUBG_RECENT_MATCH_LIMIT,
    ) -> tuple[list[dict[str, Any]], dict[str, Any]]:
        limited_match_ids = match_ids[:match_limit]
        match_history_by_index: list[dict[str, Any] | None] = [None] * len(limited_match_ids)
        semaphore = asyncio.Semaphore(PUBG_MATCH_ANALYSIS_CONCURRENCY)

        async def analyze_match(index: int, match_id: str) -> None:
            async with semaphore:
                resource = await self.fetch_match_resource(platform, match_id)
                if resource is None:
                    return

                summary = self.parse_match_summary(
                    resource["match_payload"],
                    player_account_id,
                    resource["telemetry_events"],
                )
                if summary is not None:
                    self.cache_match_summary(platform, player_account_id, match_id, summary)
                    match_history_by_index[index] = summary

        tasks: list[asyncio.Task[None]] = []
        for index, match_id in enumerate(limited_match_ids):
            cached_summary = self.get_cached_match_summary(platform, player_account_id, match_id)
            if cached_summary is not None:
                match_history_by_index[index] = cached_summary
                continue

            tasks.append(asyncio.create_task(analyze_match(index, match_id)))

        if tasks:
            results = await asyncio.gather(*tasks, return_exceptions=True)
            for result in results:
                if isinstance(result, Exception):
                    logging.exception(
                        "Не удалось обработать один из последних PUBG матчей игрока %s",
                        player_account_id,
                        exc_info=(type(result), result, result.__traceback__),
                    )

        match_history = [
            summary
            for summary in match_history_by_index
            if summary is not None and self.is_supported_map_name(summary.get("map_name"))
        ]
        return match_history, self.aggregate_recent_match_stats(match_history)

    async def fetch_official_pubg_stats(
        self,
        player: str,
        platform: str = "steam",
        full: bool = True,
        progress_callback: PubgStatsProgressCallback | None = None,
    ) -> dict[str, Any] | None:
        if progress_callback is not None:
            await progress_callback("Ищу профиль игрока в официальном PUBG API.")
        player_data = await self.fetch_pubg_api_player(player, platform)
        if player_data is None:
            return None

        account_id = player_data.get("id")
        player_attributes = self.get_mapping(player_data.get("attributes"))
        profile_player = str(player_attributes.get("name") or player)
        if not isinstance(account_id, str) or not account_id:
            return None

        if progress_callback is not None:
            await progress_callback(f"Нашел профиль `{profile_player}`. Загружаю lifetime-статистику.")
        lifetime_payload = await self.fetch_official_pubg_json(
            platform,
            f"players/{account_id}/seasons/lifetime",
        )
        if lifetime_payload is None:
            return None

        stats: dict[str, Any] = {
            "source": "pubg_api",
            "stats_scope": "full" if full else "light",
            "platform": platform,
            "account_id": account_id,
            "player": {
                "username": profile_player,
                "id": account_id,
                "ban_type": player_attributes.get("banType"),
                "clan_id": player_attributes.get("clanId"),
                "patch_version": player_attributes.get("patchVersion"),
                "shard_id": player_attributes.get("shardId") or platform,
                "title_id": player_attributes.get("titleId"),
                "last_fetched_at": self.utc_now_iso(),
            },
            "total_overall_stats": self.convert_pubg_lifetime_stats(lifetime_payload),
            "pubg_profile_url": self.build_pubglooker_profile_url(profile_player),
        }
        relationships = self.get_mapping(player_data.get("relationships"))
        matches = self.get_mapping(relationships.get("matches"))
        stats["match_history"] = [
            {"id": match.get("id")}
            for match in self.get_sequence(matches.get("data"))
            if isinstance(match, dict) and isinstance(match.get("id"), str)
        ][:PUBG_RECENT_MATCH_LIMIT]

        if not full:
            return stats

        if progress_callback is not None:
            await progress_callback("Загружаю рейтинг, клан и мастерство выживания.")
        clan_id = player_attributes.get("clanId")
        clan_request = self.fetch_pubg_clan(clan_id, platform) if isinstance(clan_id, str) and clan_id else None
        parallel_results = await asyncio.gather(
            clan_request if clan_request is not None else asyncio.sleep(0, result=None),
            self.fetch_official_pubg_json(platform, f"players/{account_id}/survival_mastery"),
            self.get_recent_pubg_season_ids(platform),
            return_exceptions=True,
        )

        clan = parallel_results[0]
        if isinstance(clan, Exception):
            logging.exception("Не удалось получить PUBG clan для игрока %s", player, exc_info=(type(clan), clan, clan.__traceback__))
            clan = None
        if clan is not None:
            stats["clan"] = clan

        mastery_payload = parallel_results[1]
        if isinstance(mastery_payload, Exception):
            logging.exception(
                "Не удалось получить PUBG survival mastery для игрока %s",
                player,
                exc_info=(type(mastery_payload), mastery_payload, mastery_payload.__traceback__),
            )
            mastery_payload = None
        if mastery_payload is not None:
            stats["survival_mastery"] = self.convert_pubg_survival_mastery(mastery_payload)

        season_ids = parallel_results[2]
        if isinstance(season_ids, Exception):
            logging.exception(
                "Не удалось получить список PUBG сезонов для игрока %s",
                player,
                exc_info=(type(season_ids), season_ids, season_ids.__traceback__),
            )
            season_ids = []
        if not isinstance(season_ids, list):
            season_ids = []
        if progress_callback is not None:
            await progress_callback("Загружаю историю рейтинговых сезонов.")
        ranked_results = await asyncio.gather(
            *(
                self.fetch_ranked_season_stats(platform, account_id, season_id)
                for season_id in season_ids[:PUBG_RANKED_HISTORY_LIMIT]
            ),
            return_exceptions=True,
        )
        ranked_history = []
        for season_stats in ranked_results:
            if isinstance(season_stats, Exception):
                logging.exception(
                    "Не удалось получить PUBG ranked season stats для игрока %s",
                    player,
                    exc_info=(type(season_stats), season_stats, season_stats.__traceback__),
                )
                continue
            if season_stats is not None:
                ranked_history.append(season_stats)

        if ranked_history:
            stats["full_history_stats"] = ranked_history
            stats["latest_stats"] = ranked_history[0]
            stats["ranked_overall_stats"] = ranked_history[0]
            stats["season_display_name"] = ranked_history[0]["season_display_name"]

        match_ids = [
            str(match.get("id"))
            for match in self.get_sequence(stats.get("match_history"))
            if isinstance(match, dict) and isinstance(match.get("id"), str)
        ]
        if match_ids:
            if progress_callback is not None:
                await progress_callback("Загружаю последние матчи и telemetry.")
            match_history, match_analysis = await self.fetch_recent_match_analysis(platform, account_id, match_ids)
            if match_history:
                if progress_callback is not None:
                    await progress_callback("Собираю оружие, карты, тиммейтов и недавних убийц.")
                stats["match_history"] = match_history
                stats.update(match_analysis)

        return stats

    async def safe_fetch_pubg_stats(
        self,
        player: str,
        full: bool = True,
        progress_callback: PubgStatsProgressCallback | None = None,
    ) -> dict[str, Any] | None:
        cached_stats = self.get_cached_stats(player, "steam", full)
        if cached_stats is not None:
            if cached_stats.get("source") != "pubg_api":
                cached_stats = None
            else:
                if progress_callback is not None:
                    await progress_callback("Нашел свежую статистику PUBG API в кеше.")
                return cached_stats

        cached_failure = self.get_cached_stats_failure(player, "steam", full)
        if cached_failure is not None:
            self.pubg_api_last_error = cached_failure
            if progress_callback is not None:
                await progress_callback("Недавняя ошибка PUBG API ещё актуальна, новый запрос не отправляю.")
            return None

        try:
            official_stats = await self.fetch_official_pubg_stats(
                player,
                full=full,
                progress_callback=progress_callback,
            )
        except (aiohttp.ClientError, asyncio.TimeoutError, json.JSONDecodeError) as error:
            logging.exception("Не удалось получить официальную PUBG API статистику игрока %s", player)
            self.set_pubg_api_error(
                "transport",
                "Не удалось связаться с официальным PUBG API или разобрать его ответ.",
                endpoint=type(error).__name__,
            )
            official_stats = None
        if official_stats is None and self.should_retry_pubg_stats_failure():
            if progress_callback is not None:
                await progress_callback("Статистика не пришла с первого раза, повторяю запрос.")
            await asyncio.sleep(PUBG_STATS_TRANSIENT_RETRY_DELAY_SECONDS)
            try:
                official_stats = await self.fetch_official_pubg_stats(
                    player,
                    full=full,
                    progress_callback=progress_callback,
                )
            except (aiohttp.ClientError, asyncio.TimeoutError, json.JSONDecodeError) as error:
                logging.exception("Повторный запрос официальной PUBG API статистики игрока %s не удался", player)
                self.set_pubg_api_error(
                    "transport",
                    "Не удалось связаться с официальным PUBG API или разобрать его ответ.",
                    endpoint=type(error).__name__,
                )
                official_stats = None
        if official_stats is not None:
            self.cache_stats(player, "steam", official_stats, full)
            if full:
                self.cache_recent_killers_from_stats(player, "steam", official_stats)
                player_data = self.get_mapping(official_stats.get("player"))
                profile_player = player_data.get("username")
                if isinstance(profile_player, str) and profile_player.strip() and profile_player.lower() != player.lower():
                    self.cache_recent_killers_from_stats(profile_player, "steam", official_stats)
            return official_stats

        if progress_callback is not None:
            await progress_callback("Официальный PUBG API не вернул статистику.")
        if self.pubg_api_last_error:
            self.cache_stats_failure(player, "steam", full, self.pubg_api_last_error)
        return None

    async def fetch_status(self, player: str, platform: str, *, use_cache: bool = True) -> str | None:
        if use_cache:
            cached_status = self.get_cached_status(player, platform)
            if cached_status is not None:
                return cached_status

        params = {
            "platform": platform,
            "player": player,
        }
        response = await self.request_json(
            PUBG_API_URL,
            params=params,
            expected_statuses={404, 429},
        )
        if response.status == 429:
            logging.warning("PUBG Ban Checker вернул rate limit для игрока %s", player)
            return None
        if response.status == 404:
            status = PubgBanStatus.PLAYER_NOT_FOUND.value
            self.cache_status(player, platform, status)
            return status

        data = response.data
        results = data.get("results") if isinstance(data, dict) else None
        if not isinstance(results, list) or not results:
            return None

        first_result = results[0]
        if not isinstance(first_result, dict):
            return None

        status = (
            first_result.get("banStatus")
            or first_result.get("statusText")
            or first_result.get("status")
            or first_result.get("ban_status")
        )
        if not isinstance(status, str):
            return None

        self.cache_status(player, platform, status)
        return status
