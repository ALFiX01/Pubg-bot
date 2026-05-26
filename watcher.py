import asyncio
import datetime as dt
import json
import logging
import re
from contextlib import suppress
from pathlib import Path
from typing import Any, Awaitable

import aiohttp
import discord
from discord import app_commands
from discord.ext import commands

import anticheat_scoring
import cache as cache_utils
import embeds as embed_utils
import pubg_api as pubg_api_utils
from pubg_api import PubgApiMixin
from constants import *
from models import (
    PubgBanStatus,
    PubgHttpResponse,
    PubgMatchResource,
    PubgProfiles,
    PubgRecentKiller,
    PubgSuspiciousAlerts,
    PubgWatchItem,
    PubgWatchlist,
    PubgWatchState,
    datetime_to_iso,
    format_discord_timestamp,
    parse_iso_datetime,
    utc_now,
)
from storage import (
    load_pubg_profiles,
    load_pubg_suspicious_alerts,
    load_pubg_watchlist,
    write_pubg_profiles,
    write_pubg_suspicious_alerts,
    write_pubg_watchlist,
)
from player_names import PLAYER_NAME_HELP, validate_player_name
from views import (
    BanMenuView,
    BanPlayerDetailView,
    BanResultView,
    BanWatchEmptyView,
    BanWatchListView,
    BanWatchMenuView,
    BanUnwatchSelectView,
    CheckPanelView,
    ProfilePanelView,
    PubgStatsView,
    build_watch_list_view,
)

class PubgBanWatcher(PubgApiMixin):
    def __init__(
        self,
        bot: commands.Bot,
        watchlist_path: Path,
        target_guild_id: int,
        profiles_path: Path | None = None,
    ) -> None:
        self.bot = bot
        self.watchlist_path = watchlist_path
        self.profiles_path = profiles_path or watchlist_path.with_name("pubg_profiles.json")
        self.suspicious_alerts_path = watchlist_path.with_name("pubg_suspicious_alerts.json")
        self.target_guild_id = target_guild_id
        self.watchlist: PubgWatchlist = load_pubg_watchlist(watchlist_path)
        self.profiles: PubgProfiles = load_pubg_profiles(self.profiles_path)
        self.suspicious_alerts: PubgSuspiciousAlerts = load_pubg_suspicious_alerts(self.suspicious_alerts_path)
        self.lock = asyncio.Lock()
        self.dirty = False
        self.profiles_dirty = False
        self.suspicious_alerts_dirty = False
        self.save_task: asyncio.Task[None] | None = None
        self.checker_task: asyncio.Task[None] | None = None
        self.http_session: aiohttp.ClientSession | None = None
        self.last_menu_messages: dict[int, discord.Message] = {}
        self.season_cache: dict[str, tuple[str, str]] = {}
        self.season_list_cache: dict[str, tuple[list[str], str]] = {}
        self.recent_killers_cache: dict[str, tuple[list[PubgRecentKiller], str]] = {}
        self.recent_killers_tasks: dict[str, asyncio.Task[None]] = {}
        self.stats_cache: dict[str, tuple[dict[str, Any], str]] = {}
        self.stats_negative_cache: dict[str, tuple[dict[str, Any], str]] = {}
        self.match_summary_cache: dict[str, tuple[dict[str, Any], str]] = {}
        self.match_resource_cache: dict[str, tuple[PubgMatchResource, str]] = {}
        self.ranked_season_cache: dict[str, tuple[dict[str, Any] | None, str]] = {}
        self.status_cache: dict[str, tuple[str | None, str]] = {}
        self.pubg_api_last_error: dict[str, Any] = {}
        self.pubg_api_unavailable_until = 0.0
        self.pubg_api_semaphore = asyncio.Semaphore(PUBG_OFFICIAL_API_CONCURRENCY)
        self.pubg_api_rate_lock = asyncio.Lock()
        self.pubg_api_next_request_at = 0.0
        self.is_shutting_down = False

    def create_background_task(self, awaitable: Awaitable[Any], *, name: str) -> asyncio.Task[Any]:
        task = asyncio.create_task(awaitable, name=name)
        task.add_done_callback(self.log_background_task_result)
        return task

    def log_background_task_result(self, task: asyncio.Task[Any]) -> None:
        try:
            task.result()
        except asyncio.CancelledError:
            return
        except Exception:
            logging.exception("PUBG background task failed: %s", task.get_name())

    def add_app_commands(self) -> None:
        def add_command(command: app_commands.Command) -> None:
            if hasattr(app_commands, "allowed_contexts"):
                command = app_commands.allowed_contexts(guilds=True, dms=True, private_channels=True)(command)
            if hasattr(app_commands, "allowed_installs"):
                command = app_commands.allowed_installs(guilds=True, users=True)(command)
            self.bot.tree.add_command(command)

        async def pubg(interaction: discord.Interaction) -> None:
            await self.open_main_menu(interaction)

        async def pubgcheck(interaction: discord.Interaction, ник: str | None = None) -> None:
            await self.run_quick_check(interaction, ник)

        async def pubgstats(interaction: discord.Interaction, ник: str | None = None) -> None:
            await self.run_quick_stats(interaction, ник)

        async def pubgwatch(interaction: discord.Interaction, ник: str | None = None) -> None:
            await self.run_quick_watch(interaction, ник)

        async def pubgprofile(interaction: discord.Interaction, действие: str, ник: str | None = None) -> None:
            if действие == "show":
                await self.run_my_profile(interaction)
                return
            if действие == "clear":
                await self.run_profile_clear(interaction)
                return
            if действие == "set":
                if not ник or not ник.strip():
                    await interaction.response.send_message(
                        "Для действия `сохранить` укажи ник: `/pubgprofile действие:Изменить ник:твой_ник`.",
                        ephemeral=True,
                    )
                    return
                await self.run_profile_set(interaction, ник)
                return

            await interaction.response.send_message("Неизвестное действие профиля.", ephemeral=True)

        pubg_command = app_commands.Command(
            name="pubg",
            description="Открыть панель управления PUBG Center",
            callback=pubg,
        )
        add_command(pubg_command)

        quick_commands = (
            app_commands.Command(
                name="pubgcheck",
                description="Быстро проверить PUBG бан-статус игрока",
                callback=app_commands.describe(ник="Ник игрока Steam/PC. Если пусто, используется твой сохранённый ник.")(pubgcheck),
            ),
            app_commands.Command(
                name="pubgstats",
                description="Быстро открыть статистику PUBG",
                callback=app_commands.describe(ник="Ник игрока Steam/PC. Если пусто, используется твой сохранённый ник.")(pubgstats),
            ),
            app_commands.Command(
                name="pubgwatch",
                description="Быстро добавить игрока в PUBG-слежку",
                callback=app_commands.describe(ник="Ник игрока Steam/PC. Если пусто, используется твой сохранённый ник.")(pubgwatch),
            ),
        )
        for command in quick_commands:
            command.autocomplete("ник")(self.get_watch_autocomplete_choices)
            add_command(command)

        profile_callback = app_commands.describe(
            действие="Что сделать с сохранённым PUBG профилем",
            ник="Ник Steam/PC. Нужен только для действия `сохранить`.",
        )(
            app_commands.choices(
                действие=[
                    app_commands.Choice(name="показать", value="show"),
                    app_commands.Choice(name="сохранить", value="set"),
                    app_commands.Choice(name="удалить", value="clear"),
                ]
            )(pubgprofile)
        )
        add_command(
            app_commands.Command(
                name="pubgprofile",
                description="Управлять сохранённым PUBG профилем",
                callback=profile_callback,
            )
        )

    def schedule_save(self) -> None:
        self.dirty = True

        if self.save_task is None or self.save_task.done():
            self.save_task = self.create_background_task(self._debounced_save(), name="pubg-debounced-save")

    async def _debounced_save(self) -> None:
        try:
            await asyncio.sleep(1)
            await self.flush()
        finally:
            self.save_task = None
            if self.dirty and not self.is_shutting_down:
                self.schedule_save()

    async def flush(self) -> None:
        if not self.dirty and not self.profiles_dirty and not self.suspicious_alerts_dirty:
            return

        watchlist_snapshot: PubgWatchlist | None = None
        profiles_snapshot: PubgProfiles | None = None
        suspicious_alerts_snapshot: PubgSuspiciousAlerts | None = None
        async with self.lock:
            if self.dirty:
                watchlist_snapshot = {
                    user_id: [item.copy() for item in items]
                    for user_id, items in self.watchlist.items()
                }
                self.dirty = False
            if self.profiles_dirty:
                profiles_snapshot = self.profiles.copy()
                self.profiles_dirty = False
            if self.suspicious_alerts_dirty:
                suspicious_alerts_snapshot = {
                    user_id: {player_key: alert.copy() for player_key, alert in alerts.items()}
                    for user_id, alerts in self.suspicious_alerts.items()
                }
                self.suspicious_alerts_dirty = False

        try:
            if watchlist_snapshot is not None:
                await asyncio.to_thread(write_pubg_watchlist, self.watchlist_path, watchlist_snapshot)
            if profiles_snapshot is not None:
                await asyncio.to_thread(write_pubg_profiles, self.profiles_path, profiles_snapshot)
            if suspicious_alerts_snapshot is not None:
                await asyncio.to_thread(
                    write_pubg_suspicious_alerts,
                    self.suspicious_alerts_path,
                    suspicious_alerts_snapshot,
                )
        except OSError:
            if watchlist_snapshot is not None:
                self.dirty = True
            if profiles_snapshot is not None:
                self.profiles_dirty = True
            if suspicious_alerts_snapshot is not None:
                self.suspicious_alerts_dirty = True
            logging.exception("Не удалось сохранить PUBG data")

    def normalize_status(self, status: str | None) -> str:
        return (status or "").strip().lower()

    def localize_status(self, status: str | None, fallback: str = "неизвестно") -> str:
        status_model = PubgBanStatus.from_value(status)
        if status_model is None:
            normalized_status = self.normalize_status(status)
            if not normalized_status:
                return fallback
            return status or fallback
        return PUBG_STATUS_LABELS.get(status_model.value, status or fallback)

    def is_player_not_found(self, status: str | None) -> bool:
        status_model = PubgBanStatus.from_value(status)
        return status_model in {PubgBanStatus.PLAYER_NOT_FOUND, PubgBanStatus.NOT_FOUND}

    def is_trackable_status(self, status: str | None) -> bool:
        status_model = PubgBanStatus.from_value(status)
        return status_model.is_trackable if status_model is not None else False

    def utc_now_iso(self) -> str:
        return datetime_to_iso(utc_now())

    def is_expired(self, item: PubgWatchState) -> bool:
        expires_at = parse_iso_datetime(item.get("expires_at", ""))
        return expires_at is not None and expires_at <= utc_now()

    def get_watch_type(self, item: PubgWatchState) -> str:
        watch_type = item.get("watch_type", "manual")
        return watch_type if watch_type in {"manual", "ban_subscription", "smart"} else "manual"

    def get_watch_type_label(self, item: PubgWatchState) -> str:
        return {
            "manual": "обычная слежка",
            "ban_subscription": "подписка на бан",
            "smart": "умное отслеживание",
        }.get(self.get_watch_type(item), "обычная слежка")

    def get_watch_duration_days(self, watch_type: str) -> int:
        if watch_type == "ban_subscription":
            return PUBG_BAN_SUBSCRIPTION_DURATION_DAYS
        if watch_type == "smart":
            return PUBG_SMART_WATCH_DURATION_DAYS
        return PUBG_WATCH_DURATION_DAYS

    def build_suspicious_alert_key(self, player: str, platform: str = "steam") -> str:
        return f"{platform}:{player.strip().lower()}"

    def validate_platform(self, platform: str) -> str | None:
        platform = platform.lower().strip()
        return platform if platform in PUBG_ALLOWED_PLATFORMS else None

    def build_platform_error_embed(self) -> discord.Embed:
        return self.build_error_embed("Поддерживается только платформа `steam`.")

    def validate_player(self, player: object) -> tuple[str | None, str | None]:
        validation = validate_player_name(player)
        return validation.value, validation.error

    def build_player_name_error_embed(self, error: str | None = None) -> discord.Embed:
        return self.build_error_embed(error or "Укажи PUBG ник.", PLAYER_NAME_HELP)

    async def get_saved_profile(self, user_id: int) -> str | None:
        async with self.lock:
            player = self.profiles.get(str(user_id))
        return player if player else None

    async def set_saved_profile(self, user_id: int, player: str) -> str:
        validated_player, error = self.validate_player(player)
        if validated_player is None:
            raise ValueError(error or "invalid player name")

        player = validated_player
        async with self.lock:
            self.profiles[str(user_id)] = player
            self.profiles_dirty = True
            self.schedule_save()
        return player

    async def clear_saved_profile(self, user_id: int) -> str | None:
        async with self.lock:
            removed = self.profiles.pop(str(user_id), None)
            if removed is not None:
                self.profiles_dirty = True
                self.schedule_save()
        return removed

    async def resolve_player_argument(self, interaction: discord.Interaction, player: str | None) -> str | None:
        raw_player = (player or "").strip()
        if raw_player:
            validated_player, _error = self.validate_player(raw_player)
            return validated_player
        saved_player = await self.get_saved_profile(interaction.user.id)
        if saved_player is None:
            return None
        validated_player, _error = self.validate_player(saved_player)
        return validated_player

    def is_ttl_cache_fresh(self, cached_at: str, max_age: dt.timedelta) -> bool:
        return cache_utils.is_ttl_cache_fresh(cached_at, max_age)

    def trim_cache(self, cache: dict[str, Any], max_items: int) -> None:
        cache_utils.trim_cache(cache, max_items)

    def build_stats_cache_key(self, player: str, platform: str = "steam", full: bool = True) -> str:
        scope = "full" if full else "light"
        return f"{platform}:{scope}:{player.strip().lower()}"

    def get_cached_stats(self, player: str, platform: str = "steam", full: bool = True) -> dict[str, Any] | None:
        cache_keys = [self.build_stats_cache_key(player, platform, full)]
        if not full:
            cache_keys.append(self.build_stats_cache_key(player, platform, True))

        for cache_key in cache_keys:
            cached = self.stats_cache.get(cache_key)
            if cached is None:
                continue

            stats, cached_at = cached
            if not self.is_ttl_cache_fresh(cached_at, dt.timedelta(minutes=PUBG_STATS_CACHE_TTL_MINUTES)):
                self.stats_cache.pop(cache_key, None)
                continue
            return stats.copy()
        return None

    def get_cached_stats_failure(self, player: str, platform: str = "steam", full: bool = True) -> dict[str, Any] | None:
        cache_key = self.build_stats_cache_key(player, platform, full)
        cached = self.stats_negative_cache.get(cache_key)
        if cached is None:
            return None

        failure, cached_at = cached
        if self.is_ttl_cache_fresh(cached_at, dt.timedelta(seconds=PUBG_STATS_NEGATIVE_CACHE_TTL_SECONDS)):
            return failure.copy()

        self.stats_negative_cache.pop(cache_key, None)
        return None

    def cache_stats_failure(self, player: str, platform: str, full: bool, failure: dict[str, Any]) -> None:
        cache_key = self.build_stats_cache_key(player, platform, full)
        self.stats_negative_cache[cache_key] = (failure.copy(), self.utc_now_iso())
        self.trim_cache(self.stats_negative_cache, PUBG_STATS_CACHE_MAX_ITEMS)

    def cache_stats(self, player: str, platform: str, stats: dict[str, Any], full: bool) -> None:
        cache_key = self.build_stats_cache_key(player, platform, full)
        now_iso = self.utc_now_iso()
        self.stats_cache[cache_key] = (stats.copy(), now_iso)
        self.stats_negative_cache.pop(cache_key, None)
        if not full and self.is_full_pubg_stats(stats):
            full_key = self.build_stats_cache_key(player, platform, True)
            self.stats_cache[full_key] = (stats.copy(), now_iso)
            self.stats_negative_cache.pop(full_key, None)
        profile_player = self.get_mapping(stats.get("player")).get("username")
        if isinstance(profile_player, str) and profile_player.strip() and profile_player.lower() != player.lower():
            alias_key = self.build_stats_cache_key(profile_player, platform, full)
            self.stats_cache[alias_key] = (stats.copy(), now_iso)
            self.stats_negative_cache.pop(alias_key, None)
            if not full and self.is_full_pubg_stats(stats):
                full_alias_key = self.build_stats_cache_key(profile_player, platform, True)
                self.stats_cache[full_alias_key] = (stats.copy(), now_iso)
                self.stats_negative_cache.pop(full_alias_key, None)
        self.trim_cache(self.stats_cache, PUBG_STATS_CACHE_MAX_ITEMS)

    def is_full_pubg_stats(self, stats: dict[str, Any] | None) -> bool:
        if stats is None:
            return False
        if stats.get("source") != "pubg_api":
            return True
        return stats.get("stats_scope") == "full"

    def build_recent_killers_cache_key(self, player: str, platform: str = "steam") -> str:
        return f"{platform}:{player.strip().lower()}"

    def is_recent_killers_cache_fresh(self, cached_at: str) -> bool:
        return self.is_ttl_cache_fresh(cached_at, dt.timedelta(minutes=PUBG_RECENT_KILLER_CACHE_TTL_MINUTES))

    def extract_recent_killers_from_matches(self, matches: list[dict[str, Any]]) -> list[PubgRecentKiller]:
        killers_by_name: dict[str, PubgRecentKiller] = {}
        name_order: list[str] = []

        for match in matches:
            if not self.is_supported_map_name(match.get("map_name")):
                continue
            telemetry = self.get_mapping(match.get("telemetry"))
            killer_name = str(telemetry.get("death_by") or "").strip()
            if not killer_name:
                continue

            key = killer_name.lower()
            killer = killers_by_name.get(key)
            if killer is None:
                killer = {
                    "name": killer_name,
                    "match_count": 0,
                    "weapon": str(telemetry.get("death_weapon") or "").strip(),
                    "map_name": str(match.get("map_name") or "").strip(),
                    "created_at": str(match.get("created_at") or "").strip(),
                }
                killers_by_name[key] = killer
                name_order.append(key)

            killer["match_count"] += 1

        return [killers_by_name[key] for key in name_order[:PUBG_RECENT_KILLER_SUGGESTION_LIMIT]]

    def cache_recent_killers_from_stats(self, player: str, platform: str, stats: dict[str, Any]) -> None:
        matches = [
            match
            for match in self.get_sequence(stats.get("match_history"))
            if isinstance(match, dict) and "telemetry" in match
        ]
        if not matches:
            return

        killers = self.extract_recent_killers_from_matches(matches)
        cache_key = self.build_recent_killers_cache_key(player, platform)
        self.recent_killers_cache[cache_key] = (killers, self.utc_now_iso())

    async def fetch_recent_killers_for_player(self, player: str, platform: str = "steam") -> list[PubgRecentKiller]:
        player_data = await self.fetch_pubg_api_player(player, platform)
        if player_data is None:
            return []

        account_id = player_data.get("id")
        if not isinstance(account_id, str) or not account_id:
            return []

        relationships = self.get_mapping(player_data.get("relationships"))
        matches = self.get_mapping(relationships.get("matches"))
        match_ids = [
            str(match.get("id"))
            for match in self.get_sequence(matches.get("data"))
            if isinstance(match, dict) and isinstance(match.get("id"), str)
        ][:PUBG_RECENT_KILLER_MATCH_LIMIT]
        if not match_ids:
            return []

        match_history, _match_analysis = await self.fetch_recent_match_analysis(
            platform,
            account_id,
            match_ids,
            match_limit=PUBG_RECENT_KILLER_MATCH_LIMIT,
        )
        return self.extract_recent_killers_from_matches(match_history)

    async def refresh_recent_killers_cache(self, player: str, platform: str = "steam") -> None:
        cache_key = self.build_recent_killers_cache_key(player, platform)
        try:
            killers = await self.fetch_recent_killers_for_player(player, platform)
            self.recent_killers_cache[cache_key] = (killers, self.utc_now_iso())
        except (aiohttp.ClientError, asyncio.TimeoutError, json.JSONDecodeError):
            logging.exception("Не удалось обновить список убийц PUBG для игрока %s", player)
        finally:
            self.recent_killers_tasks.pop(cache_key, None)

    def schedule_recent_killers_refresh(self, player: str, platform: str = "steam") -> asyncio.Task[None] | None:
        if not PUBG_OFFICIAL_API_KEY or self.is_shutting_down:
            return None

        cache_key = self.build_recent_killers_cache_key(player, platform)
        if cache_key in self.recent_killers_tasks:
            return self.recent_killers_tasks[cache_key]

        task = self.create_background_task(
            self.refresh_recent_killers_cache(player, platform),
            name=f"pubg-recent-killers-{player}",
        )
        self.recent_killers_tasks[cache_key] = task
        return task

    def get_cached_recent_killers_for_panel(
        self,
        player: str,
        platform: str = "steam",
        *,
        allow_stale: bool = False,
    ) -> list[PubgRecentKiller]:
        cache_key = self.build_recent_killers_cache_key(player, platform)
        cached = self.recent_killers_cache.get(cache_key)
        if cached is None:
            return []

        killers, cached_at = cached
        if allow_stale or self.is_recent_killers_cache_fresh(cached_at):
            return killers
        return []

    async def wait_recent_killers_refresh(self, player: str, platform: str = "steam") -> None:
        cache_key = self.build_recent_killers_cache_key(player, platform)
        refresh_task = self.recent_killers_tasks.get(cache_key)
        if refresh_task is None:
            return

        with suppress(asyncio.CancelledError, Exception):
            await asyncio.shield(refresh_task)

    async def get_recent_killer_suggestions(self, player: str, platform: str = "steam") -> list[PubgRecentKiller]:
        if not PUBG_OFFICIAL_API_KEY:
            return []

        cache_key = self.build_recent_killers_cache_key(player, platform)
        cached = self.recent_killers_cache.get(cache_key)
        if cached is not None:
            killers, cached_at = cached
            if self.is_recent_killers_cache_fresh(cached_at):
                return killers

        self.schedule_recent_killers_refresh(player, platform)
        return cached[0] if cached is not None else []

    async def get_recent_killers_for_panel(
        self,
        player: str,
        platform: str = "steam",
        force_refresh: bool = False,
    ) -> list[PubgRecentKiller]:
        if not PUBG_OFFICIAL_API_KEY:
            return []

        cache_key = self.build_recent_killers_cache_key(player, platform)
        cached = self.recent_killers_cache.get(cache_key)
        if not force_refresh and cached is not None:
            killers, cached_at = cached
            if self.is_recent_killers_cache_fresh(cached_at):
                return killers

        try:
            killers = await self.fetch_recent_killers_for_player(player, platform)
        except (aiohttp.ClientError, asyncio.TimeoutError, json.JSONDecodeError):
            logging.exception("Не удалось получить список убийц PUBG для панели игрока %s", player)
            if cached is not None:
                return cached[0]
            return []

        self.recent_killers_cache[cache_key] = (killers, self.utc_now_iso())
        return killers

    async def analyze_suspicious_player(
        self,
        player: str,
        platform: str = "steam",
    ) -> dict[str, Any] | None:
        status = await self.safe_fetch_status(player, platform, use_cache=True)
        stats = await self.safe_fetch_pubg_stats(player, full=True)
        verdict = anticheat_scoring.score_anticheat_probability(stats, ban_status=self.normalize_status(status))
        if verdict is None:
            return None

        probability = verdict.get("probability")
        if isinstance(probability, bool) or not isinstance(probability, int):
            return None

        return {
            "player": player,
            "platform": platform,
            "status": status,
            "stats": stats,
            "verdict": verdict,
            "probability": probability,
        }

    async def find_suspicious_recent_killers(
        self,
        profile_player: str,
        platform: str = "steam",
        *,
        threshold: int = PUBG_SUSPICIOUS_ALERT_THRESHOLD,
        user_id: str | None = None,
        skip_notified: bool = False,
    ) -> list[dict[str, Any]]:
        if not PUBG_OFFICIAL_API_KEY:
            return []

        killers = await self.get_recent_killers_for_panel(profile_player, platform)
        results: list[dict[str, Any]] = []
        for killer in killers[:PUBG_SUSPICIOUS_SCAN_MAX_KILLERS]:
            killer_name = killer["name"]
            if killer_name.lower() == profile_player.lower():
                continue
            if skip_notified and user_id is not None:
                alert_key = self.build_suspicious_alert_key(killer_name, platform)
                async with self.lock:
                    if alert_key in self.suspicious_alerts.get(user_id, {}):
                        continue

            analysis = await self.analyze_suspicious_player(killer_name, platform)
            if analysis is None or analysis["probability"] < threshold:
                continue
            analysis["killer"] = killer
            results.append(analysis)

        results.sort(key=lambda item: item["probability"], reverse=True)
        return results

    def build_suspicious_reason_lines(self, verdict: dict[str, Any]) -> list[str]:
        reasons = verdict.get("reasons")
        if not isinstance(reasons, list):
            return []
        return [str(reason)[:160] for reason in reasons if str(reason).strip()][:3]

    async def remember_suspicious_alert(
        self,
        user_id: str,
        player: str,
        profile_player: str,
        verdict: dict[str, Any],
        platform: str = "steam",
    ) -> None:
        probability = verdict.get("probability")
        label = verdict.get("label")
        async with self.lock:
            self.suspicious_alerts.setdefault(user_id, {})[self.build_suspicious_alert_key(player, platform)] = {
                "player": player,
                "profile_player": profile_player,
                "notified_at": self.utc_now_iso(),
                "probability": probability if isinstance(probability, int) and not isinstance(probability, bool) else 0,
                "label": str(label or "")[:32],
                "reasons": self.build_suspicious_reason_lines(verdict),
            }
            self.suspicious_alerts_dirty = True
            self.schedule_save()

    def build_suspicious_killer_alert_embed(
        self,
        profile_player: str,
        killer: PubgRecentKiller,
        analysis: dict[str, Any],
    ) -> discord.Embed:
        player = analysis["player"]
        status = analysis.get("status")
        verdict = self.get_mapping(analysis.get("verdict"))
        probability = analysis.get("probability", 0)
        label = str(verdict.get("label") or "повышенная")
        reason_lines = self.build_suspicious_reason_lines(verdict)
        context_parts = []
        if killer["match_count"] > 1:
            context_parts.append(f"убил тебя {killer['match_count']} раз")
        else:
            context_parts.append("убил тебя в последних матчах")
        if killer["weapon"]:
            context_parts.append(self.clean_weapon_name(killer["weapon"]))
        if killer["map_name"]:
            context_parts.append(self.clean_map_name(killer["map_name"]))

        embed = self.build_base_embed(
            title="Подозрительный игрок после матча",
            description=(
                f"В последних матчах `{profile_player}` попался игрок `{player}`.\n"
                f"Контекст: {', '.join(context_parts)}.\n"
                f"Оценка: `{label} вероятность ({probability}%)`.\n"
                f"Бан-статус: `{self.format_status_summary(status)}`"
            ),
            color=discord.Color.orange(),
            url=self.build_pubglooker_profile_url(player),
        )
        embed.add_field(
            name="Почему стоит проверить",
            value="\n".join(f"- {reason}" for reason in reason_lines) if reason_lines else "Статистика выглядит выше обычного.",
            inline=False,
        )
        embed.add_field(
            name="Что дальше",
            value="Открой `/pubg` -> `Отслеживание` -> `Следить за подозрительными`, чтобы бот сам добавил таких игроков в слежку.",
            inline=False,
        )
        return embed

    async def notify_suspicious_recent_killers_for_user(self, user_id: str, profile_player: str) -> int:
        analyses = await self.find_suspicious_recent_killers(
            profile_player,
            "steam",
            threshold=PUBG_SUSPICIOUS_ALERT_THRESHOLD,
            user_id=user_id,
            skip_notified=True,
        )
        if not analyses:
            return 0

        sent_count = 0
        try:
            user = await self.bot.fetch_user(int(user_id))
        except (ValueError, discord.HTTPException):
            logging.exception("Не удалось получить пользователя %s для PUBG suspicious alert", user_id)
            return 0

        for analysis in analyses[:PUBG_SUSPICIOUS_ALERT_MAX_PER_USER]:
            killer = analysis.get("killer")
            if not isinstance(killer, dict):
                continue
            player = str(analysis["player"])
            try:
                await user.send(embed=self.build_suspicious_killer_alert_embed(profile_player, killer, analysis))
            except discord.Forbidden:
                logging.warning("Не удалось отправить PUBG suspicious alert пользователю %s: личные сообщения закрыты", user_id)
                return sent_count
            except discord.HTTPException:
                logging.exception("Discord API не смог отправить PUBG suspicious alert пользователю %s", user_id)
                continue

            await self.remember_suspicious_alert(user_id, player, profile_player, analysis["verdict"])
            sent_count += 1

        return sent_count

    async def smart_watch_suspicious_for_user(self, user_id: int, profile_player: str) -> dict[str, Any]:
        analyses = await self.find_suspicious_recent_killers(
            profile_player,
            "steam",
            threshold=PUBG_SMART_WATCH_THRESHOLD,
        )
        result: dict[str, Any] = {
            "profile_player": profile_player,
            "checked": len(analyses),
            "added": [],
            "updated": [],
            "skipped": [],
            "limit_reached": False,
            "api_available": bool(PUBG_OFFICIAL_API_KEY),
        }
        if not PUBG_OFFICIAL_API_KEY:
            return result

        for analysis in analyses:
            player = str(analysis["player"])
            status = analysis.get("status")
            if status is None or not self.is_trackable_status(status):
                result["skipped"].append(player)
                continue

            verdict = self.get_mapping(analysis.get("verdict"))
            item, add_result = await self.add_watch_for_user(
                user_id,
                player,
                "steam",
                status,
                watch_type="smart",
                source_player=profile_player,
                risk_score=analysis["probability"],
                risk_label=str(verdict.get("label") or ""),
                risk_reasons=self.build_suspicious_reason_lines(verdict),
            )
            if add_result == "invalid":
                result["skipped"].append(player)
                continue
            if add_result == "limit" or item is None:
                result["limit_reached"] = True
                break
            if add_result == "updated":
                result["updated"].append(player)
            else:
                result["added"].append(player)

        return result

    def build_status_cache_key(self, player: str, platform: str = "steam") -> str:
        return f"{platform}:{player.strip().lower()}"

    def get_cached_status(self, player: str, platform: str = "steam") -> str | None:
        cached = self.status_cache.get(self.build_status_cache_key(player, platform))
        if cached is None:
            return None

        status, cached_at = cached
        if self.is_ttl_cache_fresh(cached_at, dt.timedelta(seconds=PUBG_STATUS_CACHE_TTL_SECONDS)):
            return status

        self.status_cache.pop(self.build_status_cache_key(player, platform), None)
        return None

    def cache_status(self, player: str, platform: str, status: str | None) -> None:
        if status is None:
            return
        self.status_cache[self.build_status_cache_key(player, platform)] = (status, self.utc_now_iso())
        self.trim_cache(self.status_cache, PUBG_STATUS_CACHE_MAX_ITEMS)

    def get_retry_after_delay(self, value: str | None) -> float | None:
        return pubg_api_utils.get_retry_after_delay(value)

    def build_retry_delay(self, attempt: int, response: aiohttp.ClientResponse | None = None) -> float:
        return pubg_api_utils.build_retry_delay(attempt, response)

    def safe_log_url(self, url: str) -> str:
        return pubg_api_utils.safe_log_url(url)

    async def wait_for_pubg_api_rate_limit(self) -> None:
        async with self.pubg_api_rate_lock:
            loop = asyncio.get_running_loop()
            now = loop.time()
            if self.pubg_api_next_request_at > now:
                await asyncio.sleep(self.pubg_api_next_request_at - now)
                now = loop.time()
            self.pubg_api_next_request_at = now + PUBG_OFFICIAL_API_MIN_INTERVAL_SECONDS

    def set_pubg_api_error(self, kind: str, message: str, *, retry_after: float | None = None, endpoint: str = "") -> None:
        retry_after_text = ""
        if retry_after is not None:
            retry_after_text = f"{round(retry_after)} сек."
            self.pubg_api_unavailable_until = max(
                self.pubg_api_unavailable_until,
                asyncio.get_running_loop().time() + min(retry_after, PUBG_HTTP_TOTAL_TIMEOUT_SECONDS * 3),
            )
        self.pubg_api_last_error = {
            "kind": kind,
            "message": message,
            "retry_after": retry_after_text,
            "endpoint": endpoint,
            "created_at": self.utc_now_iso(),
        }

    def clear_pubg_api_error(self) -> None:
        self.pubg_api_last_error = {}
        self.pubg_api_unavailable_until = 0.0

    def get_pubg_api_error_description(self) -> str:
        message = str(self.pubg_api_last_error.get("message") or "").strip()
        if not message:
            return "Официальный PUBG API не вернул статистику для этого игрока."
        retry_after = str(self.pubg_api_last_error.get("retry_after") or "").strip()
        if retry_after:
            return f"{message} Повторите запрос примерно через {retry_after}"
        return message

    def should_skip_pubg_api_request(self) -> bool:
        return self.pubg_api_unavailable_until > asyncio.get_running_loop().time()

    def format_recent_killer_choice_name(self, killer: PubgRecentKiller) -> str:
        name = killer["name"]
        count = killer["match_count"]
        details = []
        if count > 1:
            details.append(f"{count} раз")
        if killer["weapon"]:
            details.append(killer["weapon"])
        if killer["map_name"]:
            details.append(killer["map_name"])

        suffix = ", ".join(details)
        if suffix:
            return f"{name} (убил: {suffix})"[:100]
        return f"{name} (убил в последних матчах)"[:100]

    async def safe_fetch_status(self, player: str, platform: str, *, use_cache: bool = True) -> str | None:
        try:
            return await self.fetch_status(player, platform, use_cache=use_cache)
        except (aiohttp.ClientError, asyncio.TimeoutError, json.JSONDecodeError):
            logging.exception("Не удалось проверить PUBG-статус игрока %s (%s)", player, platform)
            return None

    async def get_http_session(self) -> aiohttp.ClientSession:
        if self.http_session is None or self.http_session.closed:
            timeout = aiohttp.ClientTimeout(
                total=PUBG_HTTP_TOTAL_TIMEOUT_SECONDS,
                connect=PUBG_HTTP_CONNECT_TIMEOUT_SECONDS,
            )
            connector = aiohttp.TCPConnector(
                limit=PUBG_HTTP_MAX_CONNECTIONS,
                limit_per_host=PUBG_HTTP_MAX_CONNECTIONS_PER_HOST,
                ttl_dns_cache=300,
            )
            self.http_session = aiohttp.ClientSession(timeout=timeout, connector=connector)

        return self.http_session

    async def request_json(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        expected_statuses: set[int] | None = None,
        content_type: str | None = None,
    ) -> PubgHttpResponse:
        expected_statuses = expected_statuses or set()
        session = await self.get_http_session()
        log_url = self.safe_log_url(url)
        for attempt in range(PUBG_HTTP_RETRY_ATTEMPTS + 1):
            try:
                async with session.get(url, params=params, headers=headers) as response:
                    if response.status in PUBG_HTTP_RETRY_STATUSES and attempt < PUBG_HTTP_RETRY_ATTEMPTS:
                        delay = self.build_retry_delay(attempt, response)
                        logging.warning("HTTP JSON retry: status=%s url=%s delay=%.2fs", response.status, log_url, delay)
                        response.release()
                        await asyncio.sleep(delay)
                        continue
                    if response.status >= 400 and response.status not in expected_statuses:
                        logging.warning("HTTP JSON error: status=%s url=%s", response.status, log_url)
                        response.raise_for_status()
                    try:
                        data = await response.json(content_type=content_type)
                    except (aiohttp.ContentTypeError, json.JSONDecodeError):
                        if response.status in expected_statuses:
                            data = None
                        else:
                            raise
                    return PubgHttpResponse(response.status, response.headers, data=data)
            except (aiohttp.ClientError, asyncio.TimeoutError):
                if attempt >= PUBG_HTTP_RETRY_ATTEMPTS:
                    raise
                delay = self.build_retry_delay(attempt)
                logging.warning("HTTP JSON transport retry: url=%s delay=%.2fs", log_url, delay)
                await asyncio.sleep(delay)

        raise RuntimeError("unreachable http retry state")

    async def request_text(
        self,
        url: str,
        *,
        params: dict[str, str] | None = None,
        headers: dict[str, str] | None = None,
        expected_statuses: set[int] | None = None,
    ) -> PubgHttpResponse:
        expected_statuses = expected_statuses or set()
        session = await self.get_http_session()
        log_url = self.safe_log_url(url)
        for attempt in range(PUBG_HTTP_RETRY_ATTEMPTS + 1):
            try:
                async with session.get(url, params=params, headers=headers) as response:
                    if response.status in PUBG_HTTP_RETRY_STATUSES and attempt < PUBG_HTTP_RETRY_ATTEMPTS:
                        delay = self.build_retry_delay(attempt, response)
                        logging.warning("HTTP text retry: status=%s url=%s delay=%.2fs", response.status, log_url, delay)
                        response.release()
                        await asyncio.sleep(delay)
                        continue
                    if response.status >= 400 and response.status not in expected_statuses:
                        logging.warning("HTTP text error: status=%s url=%s", response.status, log_url)
                        response.raise_for_status()
                    text = await response.text()
                    return PubgHttpResponse(response.status, response.headers, text=text)
            except (aiohttp.ClientError, asyncio.TimeoutError):
                if attempt >= PUBG_HTTP_RETRY_ATTEMPTS:
                    raise
                delay = self.build_retry_delay(attempt)
                logging.warning("HTTP text transport retry: url=%s delay=%.2fs", log_url, delay)
                await asyncio.sleep(delay)

        raise RuntimeError("unreachable http retry state")

    def build_pubglooker_profile_url(self, player: str) -> str:
        return pubg_api_utils.build_pubglooker_profile_url(player)

    def build_official_pubg_headers(self) -> dict[str, str]:
        return pubg_api_utils.build_official_pubg_headers()

    async def send_log(self, description: str, color: discord.Color | None = None) -> None:
        channel = self.bot.get_channel(PUBG_LOG_CHANNEL_ID)
        if channel is None:
            with suppress(discord.HTTPException, discord.NotFound, discord.Forbidden):
                channel = await self.bot.fetch_channel(PUBG_LOG_CHANNEL_ID)

        if channel is None or not hasattr(channel, "send"):
            logging.warning("PUBG log channel %s is not messageable or not found", PUBG_LOG_CHANNEL_ID)
            return

        embed = discord.Embed(
            title="PUBG Ban Watcher",
            description=description,
            color=color or discord.Color.blurple(),
            timestamp=utc_now(),
        )
        self.apply_embed_style(embed)
        with suppress(discord.HTTPException, discord.Forbidden):
            await channel.send(embed=embed)

    async def get_user_watches(self, user_id: int) -> list[PubgWatchState]:
        async with self.lock:
            return [item.copy() for item in self.watchlist.get(str(user_id), [])]

    async def get_user_watch(self, user_id: int, player: str, platform: str = "steam") -> PubgWatchState | None:
        async with self.lock:
            for item in self.watchlist.get(str(user_id), []):
                if item["platform"] == platform and item["player"].lower() == player.lower():
                    return item.copy()
        return None

    async def get_watch_autocomplete_choices(
        self,
        interaction: discord.Interaction,
        current: str,
    ) -> list[app_commands.Choice[str]]:
        current = current.strip().lower()
        watches = await self.get_user_watches(interaction.user.id)
        choices: list[app_commands.Choice[str]] = []
        seen_values: set[str] = set()

        def add_choice(name: str, value: str) -> None:
            value = value.strip()[:100]
            if not value:
                return
            key = value.lower()
            if key in seen_values or len(choices) >= 25:
                return
            choices.append(app_commands.Choice(name=name[:100], value=value))
            seen_values.add(key)

        saved_profile = await self.get_saved_profile(interaction.user.id)
        if saved_profile and (not current or current in saved_profile.lower()):
            add_choice(f"{saved_profile} (мой ник)", saved_profile)

        if saved_profile and len(choices) < 25:
            recent_killers = await self.get_recent_killer_suggestions(saved_profile)
            for killer in recent_killers:
                player = killer["name"]
                if current and current not in player.lower():
                    continue
                add_choice(self.format_recent_killer_choice_name(killer), player)
                if len(choices) >= 25:
                    break

        for item in watches:
            player = item["player"]
            if current and current not in player.lower():
                continue
            add_choice(player, player)
            if len(choices) >= 25:
                break
        return choices

    async def refresh_watch_for_user(
        self,
        user_id: int,
        player: str,
        platform: str = "steam",
    ) -> tuple[PubgWatchState | None, str]:
        item = await self.get_user_watch(user_id, player, platform)
        if item is None:
            return None, "missing"

        await self.check_single_watch(str(user_id), item, send_notification=False, log_result=False)
        refreshed_item = await self.get_user_watch(user_id, player, platform)
        if refreshed_item is None:
            return None, "missing"

        await self.send_log(
            f"<@{user_id}> вручную обновил слежку: `{refreshed_item['player']}` (`{platform}`).",
            self.get_status_color(refreshed_item.get("last_status")),
        )
        return refreshed_item, "updated"

    async def add_watch_for_user(
        self,
        user_id: int,
        player: str,
        platform: str,
        status: str | None,
        *,
        watch_type: str = "manual",
        source_player: str = "",
        risk_score: int = 0,
        risk_label: str = "",
        risk_reasons: list[str] | None = None,
    ) -> tuple[PubgWatchState | None, str]:
        validated_player, _error = self.validate_player(player)
        if validated_player is None:
            return None, "invalid"

        player = validated_player
        duration_days = self.get_watch_duration_days(watch_type)
        item = PubgWatchItem.create(
            player,
            platform,
            status,
            watch_type=watch_type,
            duration_days=duration_days,
            source_player=source_player,
            risk_score=risk_score,
            risk_label=risk_label,
            risk_reasons=risk_reasons,
        ).to_state()

        async with self.lock:
            user_key = str(user_id)
            watches = self.watchlist.setdefault(user_key, [])
            for index, current_item in enumerate(watches):
                if current_item["platform"] == platform and current_item["player"].lower() == player.lower():
                    watches[index] = item
                    self.schedule_save()
                    result = "updated"
                    break
            else:
                if len(watches) >= PUBG_MAX_WATCHES_PER_USER:
                    return None, "limit"

                watches.append(item)
                self.schedule_save()
                result = "added"

        action = "обновил" if result == "updated" else "добавил"
        mode = self.get_watch_type_label(item)
        await self.send_log(
            f"<@{user_id}> {action} слежку: `{player}` (`{platform}`), режим `{mode}`, статус `{status or 'unknown'}`.",
            self.get_status_color(status),
        )
        return item, result

    def build_watch_risk_from_stats(
        self,
        stats: dict[str, Any] | None,
        status: str | None,
    ) -> tuple[int, str, list[str]]:
        verdict = anticheat_scoring.score_anticheat_probability(stats, ban_status=self.normalize_status(status))
        if verdict is None:
            return 0, "", []

        probability = verdict.get("probability")
        if isinstance(probability, bool) or not isinstance(probability, int):
            probability = 0
        label = str(verdict.get("label") or "")[:32]
        reasons = self.build_suspicious_reason_lines(verdict)
        return max(0, min(probability, 100)), label, reasons

    async def update_watch_risk_for_user(
        self,
        user_id: int | str,
        player: str,
        platform: str,
        stats: dict[str, Any] | None,
        status: str | None,
    ) -> PubgWatchState | None:
        risk_score, risk_label, risk_reasons = self.build_watch_risk_from_stats(stats, status)
        if not risk_score:
            return None

        async with self.lock:
            current_items = self.watchlist.get(str(user_id), [])
            for current_item in current_items:
                if current_item["platform"] == platform and current_item["player"].lower() == player.lower():
                    current_item["risk_score"] = risk_score
                    current_item["risk_label"] = risk_label
                    current_item["risk_reasons"] = risk_reasons
                    self.schedule_save()
                    return current_item.copy()
        return None

    async def remove_watch_for_user(
        self,
        user_id: int,
        player: str | None = None,
        platform: str | None = None,
    ) -> PubgWatchState | None:
        async with self.lock:
            user_key = str(user_id)
            watches = self.watchlist.get(user_key, [])
            if not watches:
                return None

            removed: PubgWatchState | None = None
            if player is None:
                removed = watches.pop(0)
            else:
                for index, item in enumerate(watches):
                    if item["player"].lower() == player.lower() and (platform is None or item["platform"] == platform):
                        removed = watches.pop(index)
                        break

            if removed is None:
                return None

            if watches:
                self.watchlist[user_key] = watches
            else:
                self.watchlist.pop(user_key, None)
            self.schedule_save()

        await self.send_log(
            f"<@{user_id}> удалил слежку: `{removed['player']}` (`{removed['platform']}`).",
            discord.Color.orange(),
        )
        return removed

    def format_ban_card(self, player: str, platform: str, status: str | None) -> str:
        status_text = self.localize_status(status, "не удалось получить статус")
        return (
            f"**PUBG Ban Checker**\n"
            f"Игрок: `{player}`\n"
            f"Текущий статус: `{status_text}`"
        )

    def get_status_badge(self, status: str | None) -> str:
        return embed_utils.get_status_badge(self.normalize_status(status))

    def get_status_prefix(self, status: str | None) -> str:
        return embed_utils.get_status_prefix(self.normalize_status(status))

    def format_status_value(self, status: str | None, fallback: str = "неизвестно") -> str:
        return f"{self.get_status_prefix(status)} `{self.localize_status(status, fallback)}`"

    def format_status_summary(self, status: str | None, fallback: str = "неизвестно") -> str:
        status_text = self.localize_status(status, fallback)
        if status_text:
            status_text = status_text[:1].upper() + status_text[1:]
        return f"{self.get_status_prefix(status)} {status_text}"

    def apply_embed_style(self, embed: discord.Embed, footer_text: str = "PUBG Center • Steam") -> discord.Embed:
        if embed.timestamp is None:
            embed.timestamp = utc_now()
        embed.set_footer(text=footer_text)
        return embed

    def build_base_embed(
        self,
        title: str,
        description: str,
        color: discord.Color | None = None,
        url: str | None = None,
    ) -> discord.Embed:
        embed = discord.Embed(
            title=title,
            description=description,
            color=color or discord.Color.blurple(),
            url=url,
        )
        return self.apply_embed_style(embed)

    def build_loading_embed(self, description: str) -> discord.Embed:
        embed = self.build_base_embed("Выполняю запрос", f"⏳ {description}", discord.Color.blurple())
        embed.add_field(
            name="Статус",
            value="Запрос отправлен. Сообщение обновится автоматически после получения данных.",
            inline=False,
        )
        return embed

    def get_stats_progress_key(self, step: str | None) -> str | None:
        normalized = (step or "").lower()
        if not normalized:
            return None
        if "профил" in normalized or "кеш" in normalized:
            return "profile"
        if "lifetime" in normalized:
            return "lifetime"
        if any(marker in normalized for marker in ("рейтинг", "сезон", "клан", "мастерств")):
            return "ranked"
        if "матч" in normalized or "telemetry" in normalized:
            return "matches"
        if any(marker in normalized for marker in ("оруж", "карт", "тиммейт", "убийц")):
            return "details"
        return None

    def build_stats_progress_value(self, steps: list[str], current_step: str | None = None) -> str:
        progress_steps = [
            ("profile", "Профиль игрока"),
            ("lifetime", "Lifetime-статистика"),
            ("ranked", "Рейтинг и сезоны"),
            ("matches", "Матчи и telemetry"),
            ("details", "Оружие, карты и тиммейты"),
        ]
        completed_keys = {
            key
            for key in (self.get_stats_progress_key(step) for step in steps)
            if key is not None
        }
        current_key = self.get_stats_progress_key(current_step)
        if current_key is None and not completed_keys:
            current_key = "profile"

        lines = []
        for key, label in progress_steps:
            if key == current_key:
                marker = "⏳"
            elif key in completed_keys:
                marker = "✅"
            else:
                marker = "▫️"
            lines.append(f"{marker} {label}")

        if current_step and current_key is None:
            lines.append(f"⏳ {current_step}")
        return "\n".join(lines)

    def build_stats_progress_embed(self, player: str, steps: list[str], current_step: str | None = None) -> discord.Embed:
        embed = self.build_base_embed(
            "Загружаю статистику",
            f"⏳ Собираю данные игрока `{player}`.",
            discord.Color.blurple(),
        )
        embed.add_field(name="Прогресс", value=self.build_stats_progress_value(steps, current_step), inline=False)
        if current_step:
            embed.add_field(name="Текущий этап", value=current_step, inline=False)
        return embed

    def build_anticheat_progress_value(self, steps: list[str], current_step: str | None = None) -> str:
        return self.build_stats_progress_value(steps, current_step)

    def get_status_color(self, status: str | None) -> discord.Color:
        return embed_utils.get_status_color(self.normalize_status(status))

    def get_status_image_path(self, status: str | None) -> Path | None:
        image_path = embed_utils.get_status_image_path(self.normalize_status(status))
        if image_path is None or not image_path.exists():
            return None

        return image_path

    def build_player_not_found_attachments(self) -> list[discord.File]:
        if not PUBG_PLAYER_NOT_FOUND_IMAGE_PATH.exists():
            return []

        return [discord.File(PUBG_PLAYER_NOT_FOUND_IMAGE_PATH, filename="player-not-found.png")]

    def build_menu_attachments(self) -> list[discord.File]:
        if not PUBG_MENU_IMAGE_PATH.exists():
            return []

        return [discord.File(PUBG_MENU_IMAGE_PATH, filename="pubg_ban_menu.png")]

    def build_status_attachments(self, status: str | None) -> list[discord.File]:
        image_path = self.get_status_image_path(status)
        if image_path is None:
            return []

        return [discord.File(image_path, filename=image_path.name)]

    def attach_status_image(self, embed: discord.Embed, status: str | None) -> None:
        image_path = self.get_status_image_path(status)
        if image_path is None:
            return

        embed.set_thumbnail(url=f"attachment://{image_path.name}")

    def get_mapping(self, value: object) -> dict[str, Any]:
        return value if isinstance(value, dict) else {}

    def get_sequence(self, value: object) -> list[Any]:
        return value if isinstance(value, list) else []

    def to_float(self, value: object) -> float | None:
        return anticheat_scoring.to_float(value)

    def format_number(self, value: object, digits: int = 0) -> str:
        number = self.to_float(value)
        if number is None:
            return "—"
        if digits <= 0:
            return f"{round(number):,}".replace(",", " ")
        return f"{number:.{digits}f}"

    def format_percent(self, value: object) -> str:
        number = self.to_float(value)
        if number is None:
            return "—"
        return f"{number:.1f}%"

    def format_metric(self, label: str, value: object, digits: int = 0, suffix: str = "") -> str:
        return f"{label}: `{self.format_number(value, digits)}{suffix}`"

    def format_percent_metric(self, label: str, value: object) -> str:
        return f"{label}: `{self.format_percent(value)}`"

    def short_identifier(self, value: object, head: int = 12, tail: int = 6) -> str:
        text = str(value or "").strip()
        if not text:
            return "—"
        if len(text) <= head + tail + 1:
            return text
        return f"{text[:head]}...{text[-tail:]}"

    def format_match_date(self, value: object) -> str:
        if not isinstance(value, str) or not value.strip():
            return "Дата неизвестна"

        raw_value = value.strip()
        parsed = parse_iso_datetime(raw_value)
        if parsed is not None:
            return parsed.strftime("%d.%m.%Y %H:%M UTC")
        return raw_value[:16]

    def build_compact_summary(self, stats: dict[str, Any]) -> str:
        overall = self.get_mapping(stats.get("total_overall_stats"))
        ranked = self.get_mapping(stats.get("latest_stats"))
        parts = []
        if overall:
            parts.append(
                f"Всего: `{self.format_number(overall.get('rounds_played'))}` матчей, "
                f"ADR `{self.format_number(overall.get('avg_damage'), 1)}`"
            )
        if ranked:
            parts.append(
                f"Рейтинг: `{ranked.get('tier') or '—'}`, RP `{self.format_number(ranked.get('rank_points'))}`"
            )
        return " • ".join(parts) if parts else "Официальная статистика PUBG API."

    def format_pubglooker_ban_status(self, value: object) -> str:
        raw_status = str(value or "").strip()
        normalized = re.sub(r"[^a-z]", "", raw_status.lower())
        if normalized in {"", "innocent", "notbanned", "none"}:
            return "Not banned"
        if "temporary" in normalized or normalized == "tempban":
            return "Temporarily banned"
        if "permanent" in normalized or normalized == "permaban":
            return "Permanently banned"
        return raw_status or "Unknown"

    def get_pubglooker_color(self, stats: dict[str, Any] | None) -> discord.Color:
        player = self.get_mapping(stats.get("player") if stats else None)
        raw_status = player.get("ban_type")
        if raw_status is None or not str(raw_status).strip():
            return discord.Color.blurple()
        status = self.normalize_status(self.format_pubglooker_ban_status(raw_status))
        status_model = PubgBanStatus.from_value(status)
        if status_model is not None and status_model.is_trackable:
            return self.get_status_color(status)
        return discord.Color.blurple()

    def get_pubglooker_profile_link(self, stats: dict[str, Any], player: str) -> str:
        profile_url = stats.get("pubg_profile_url")
        if isinstance(profile_url, str) and profile_url:
            return profile_url
        profile_url = stats.get("pubglooker_profile_url")
        if isinstance(profile_url, str) and profile_url:
            return profile_url
        return self.build_pubglooker_profile_url(player)

    def get_pubglooker_overall_stats(self, stats: dict[str, Any]) -> dict[str, Any]:
        for key in ("total_overall_stats", "normal_overall_stats", "ranked_overall_stats"):
            value = self.get_mapping(stats.get(key))
            if value:
                return value
        return {}

    def format_pubglooker_updated_at(self, value: object) -> str:
        if not isinstance(value, str) or not value.strip():
            return "—"

        raw_value = value.strip()
        parsed_iso = parse_iso_datetime(raw_value)
        if parsed_iso is not None:
            if abs((parsed_iso - utc_now()).total_seconds()) < 60:
                return "`только что`"
            return f"<t:{int(parsed_iso.timestamp())}:R>"
        with suppress(ValueError):
            parsed = dt.datetime.strptime(raw_value, "%Y-%m-%d %H:%M:%S").replace(tzinfo=dt.UTC)
            if abs((parsed - utc_now()).total_seconds()) < 60:
                return "`только что`"
            return f"<t:{int(parsed.timestamp())}:R>"
        return f"`{raw_value}`"

    def clean_weapon_name(self, value: object) -> str:
        weapon = str(value or "").strip()
        weapon = (
            weapon.removeprefix("Item_Weapon_")
            .removeprefix("Item_")
            .removesuffix("_C")
            .removesuffix("_C_1")
        )
        if weapon in PUBG_WEAPON_ALIASES:
            return PUBG_WEAPON_ALIASES[weapon]

        if weapon.startswith("Weap"):
            weapon = weapon.removeprefix("Weap")
        if weapon.startswith("Proj"):
            weapon = weapon.removeprefix("Proj")
        weapon = PUBG_WEAPON_CAMEL_RE.sub(" ", weapon)
        weapon = PUBG_WEAPON_ACRONYM_RE.sub(" ", weapon)
        return weapon.replace("_", " ") or "Unknown"

    def clean_map_name(self, value: object) -> str:
        map_name = str(value or "").strip()
        return PUBG_MAP_ALIASES.get(map_name, map_name.replace("_Main", "").replace("_", " ") or "Unknown")

    def is_supported_map_name(self, value: object) -> bool:
        map_name = str(value or "").strip()
        if not map_name:
            return False
        if map_name in PUBG_MAP_ALIASES:
            return True
        return self.clean_map_name(map_name) in set(PUBG_MAP_ALIASES.values())

    def get_supported_match_history(self, stats: dict[str, Any], limit: int | None = None) -> list[dict[str, Any]]:
        matches = [
            self.get_mapping(raw_match)
            for raw_match in self.get_sequence(stats.get("match_history"))
            if self.is_supported_map_name(self.get_mapping(raw_match).get("map_name"))
        ]
        return matches[:limit] if limit is not None else matches

    def clamp_embed_value(self, value: str, limit: int = 1024) -> str:
        if len(value) <= limit:
            return value
        return f"{value[:limit - 1]}…"

    def add_limited_field(
        self,
        embed: discord.Embed,
        name: str,
        value: str,
        inline: bool = False,
    ) -> None:
        embed.add_field(name=name[:256], value=self.clamp_embed_value(value), inline=inline)

    def parse_name_list(self, value: object) -> list[str]:
        if isinstance(value, list):
            return [str(item) for item in value if str(item).strip()]
        if isinstance(value, str) and value.strip():
            with suppress(json.JSONDecodeError):
                parsed = json.loads(value)
                if isinstance(parsed, list):
                    return [str(item) for item in parsed if str(item).strip()]
        return []

    def format_duration(self, seconds_value: object) -> str:
        seconds = self.to_float(seconds_value)
        if seconds is None:
            return "—"

        total_seconds = max(0, int(seconds))
        minutes, seconds = divmod(total_seconds, 60)
        hours, minutes = divmod(minutes, 60)
        if hours:
            return f"{hours}ч {minutes}м"
        return f"{minutes}м {seconds}с"

    def get_pubglooker_player_data(self, stats: dict[str, Any]) -> dict[str, Any]:
        return self.get_mapping(stats.get("player"))

    def get_pubglooker_player_name(self, player: str, stats: dict[str, Any]) -> str:
        player_data = self.get_pubglooker_player_data(stats)
        return str(player_data.get("username") or player)

    def build_pubglooker_base_embed(self, player: str, stats: dict[str, Any], section: str) -> discord.Embed:
        profile_player = self.get_pubglooker_player_name(player, stats)
        title = f"{profile_player} | {section}"
        description = self.build_compact_summary(stats)
        if stats.get("source") != "pubg_api":
            title = f"{profile_player} | {section}"
            description = f"Игрок `{profile_player}`."
        embed = discord.Embed(
            title=title,
            description=description,
            color=self.get_pubglooker_color(stats),
            url=self.get_pubglooker_profile_link(stats, profile_player),
        )
        return self.apply_embed_style(embed)

    def finish_pubglooker_embed(self, embed: discord.Embed) -> discord.Embed:
        return self.apply_embed_style(embed)

    def build_pubglooker_identity_value(self, stats: dict[str, Any]) -> str:
        player_data = self.get_pubglooker_player_data(stats)
        if stats.get("source") == "pubg_api":
            account_id = player_data.get("id") or stats.get("account_id")
            clan_id = player_data.get("clan_id")
            clan = self.get_mapping(stats.get("clan"))
            clan_name = clan.get("name")
            clan_tag = clan.get("tag")
            clan_parts = []
            if clan_tag:
                clan_parts.append(f"`{clan_tag}`")
            if clan_name:
                clan_parts.append(str(clan_name))
            if clan.get("level") is not None:
                clan_parts.append(f"ур. {self.format_number(clan.get('level'))}")
            if clan.get("member_count") is not None:
                clan_parts.append(f"{self.format_number(clan.get('member_count'))} участников")
            clan_text = " | ".join(clan_parts) if clan_parts else f"`{self.short_identifier(clan_id)}`"
            return (
                f"Аккаунт: `{self.short_identifier(account_id)}`\n"
                f"Платформа: `{player_data.get('shard_id') or stats.get('platform') or 'steam'}`\n"
                f"Клан: {clan_text}"
            )

        clan = self.get_mapping(player_data.get("clan"))
        lines = []
        if clan:
            tag = clan.get("tag")
            name = clan.get("name")
            level = clan.get("level")
            clan_parts = []
            if tag:
                clan_parts.append(f"`{tag}`")
            if name:
                clan_parts.append(str(name))
            if level:
                clan_parts.append(f"ур. {self.format_number(level)}")
            if clan_parts:
                lines.append(f"Клан: {' | '.join(clan_parts)}")

        badges = []
        for key, label in (
            ("is_esports", "esports"),
            ("is_partner", "partner"),
            ("is_streamer", "streamer"),
            ("is_live", "live"),
            ("is_trusted_contributor", "trusted"),
        ):
            if player_data.get(key):
                badges.append(label)
        twitch = player_data.get("twitch_username")
        if twitch:
            badges.append(f"Twitch: {twitch}")
        creator_code = player_data.get("creator_code")
        if creator_code:
            badges.append(f"Creator: {creator_code}")
        if badges:
            lines.append(f"Бейджи: `{', '.join(badges)}`")

        return "\n".join(lines) if lines else "Клан и бейджи не указаны."

    def season_sort_key(self, item: object) -> int:
        season = self.get_mapping(item)
        season_id = str(season.get("season_id") or "")
        match = re.search(r"(\d+)$", season_id)
        return int(match.group(1)) if match else -1

    def format_official_pubg_season_label(self, season_id: str) -> str:
        match = re.search(r"(\d+)$", season_id)
        if match is None:
            return "Текущий сезон"
        return f"Season {int(match.group(1))}"

    def build_pubglooker_survival_value(self, stats: dict[str, Any]) -> str:
        mastery = self.get_mapping(stats.get("survival_mastery"))
        if not mastery:
            return "Нет данных от `survival_mastery`."

        tier = mastery.get("tier")
        tier_text = str(tier) if tier is not None and str(tier).strip() else "—"
        return (
            f"{self.format_metric('Уровень', mastery.get('level'))} | Ранг: `{tier_text}`\n"
            f"{self.format_metric('Опыт', mastery.get('xp'))} | {self.format_metric('Матчи', mastery.get('total_matches_played'))}"
        )

    def build_pubglooker_short_survival_line(self, stats: dict[str, Any] | None) -> str:
        mastery = self.get_mapping(stats.get("survival_mastery") if stats else None)
        if not mastery:
            return ""

        tier = mastery.get("tier")
        tier_text = str(tier) if tier is not None and str(tier).strip() else "—"
        return f"Уровень: `{self.format_number(mastery.get('level'))}` | `ранг {tier_text}`\n"

    def build_pubglooker_flags_value(self, stats: dict[str, Any]) -> str:
        overall = self.get_pubglooker_overall_stats(stats)
        flags = []
        adr = self.to_float(overall.get("avg_damage"))
        win_rate = self.to_float(overall.get("win_rate"))
        kda = self.to_float(overall.get("kda"))
        team_kills = self.to_float(overall.get("team_kills"))
        suicides = self.to_float(overall.get("suicides"))
        if adr is not None and adr >= 500:
            flags.append(f"ADR выше обычного: `{self.format_number(adr, 1)}`")
        if win_rate is not None and win_rate >= 25:
            flags.append(f"Процент побед выше обычного: `{self.format_percent(win_rate)}`")
        if kda is not None and kda >= 5:
            flags.append(f"KDA выше обычного: `{self.format_number(kda, 2)}`")
        if team_kills is not None and team_kills >= 10:
            flags.append(f"Убийства тиммейтов: `{self.format_number(team_kills)}`")
        if suicides is not None and suicides >= 10:
            flags.append(f"Самоубийства: `{self.format_number(suicides)}`")

        banned_teammates = []
        for raw_teammate in self.get_sequence(stats.get("teammate_stats")):
            teammate = self.get_mapping(raw_teammate)
            ban_status = self.format_pubglooker_ban_status(teammate.get("ban_type"))
            if self.normalize_status(ban_status) in PUBG_NOTIFY_STATUSES:
                banned_teammates.append(str(teammate.get("name") or "unknown"))
        if banned_teammates:
            flags.append(f"Тиммейты с бан-статусом: `{', '.join(banned_teammates[:3])}`")

        if flags:
            return "\n".join(flags)
        if stats.get("source") == "pubg_api":
            return "По доступным официальным агрегатам ничего резкого не видно."
        return "Явных флагов по доступным данным нет."

    def get_anticheat_signal_level(self, value: float | None, warning: float, high: float) -> str:
        if value is None:
            return "нет данных"
        if value >= high:
            return "очень высоко"
        if value >= warning:
            return "выше обычного"
        return "норма"

    def build_anticheat_metric_line(
        self,
        label: str,
        value: object,
        warning: float,
        high: float,
        *,
        digits: int = 1,
        suffix: str = "",
        percent: bool = False,
    ) -> str:
        number = self.to_float(value)
        formatted = self.format_percent(number) if percent else f"{self.format_number(number, digits)}{suffix}"
        level = self.get_anticheat_signal_level(number, warning, high)
        return f"{label}: `{formatted}` - {level}"

    def build_anticheat_verdict_line(
        self,
        stats: dict[str, Any] | None,
        *,
        status: str | None = None,
        loading: bool = False,
        fallback_score: int = 0,
        fallback_label: str = "",
        fallback_reasons: list[str] | None = None,
    ) -> str:
        if loading:
            return "Вердикт: `анализируется`"

        verdict = anticheat_scoring.score_anticheat_probability(stats, ban_status=self.normalize_status(status))
        if verdict is None and fallback_score:
            reason_text = (
                f" ({', '.join(str(reason) for reason in (fallback_reasons or []) if str(reason).strip())})"
                if fallback_reasons
                else ""
            )
            return (
                f"Вердикт: `{fallback_label or 'повышенная'} вероятность стороннего софта "
                f"({fallback_score}%)`{reason_text}"
            )
        if verdict is None:
            return "Вердикт: `недостаточно данных`"

        reasons = verdict.get("reasons") or []
        reason_text = f" ({', '.join(str(reason) for reason in reasons)})" if reasons else ""
        return (
            f"Вердикт: `{verdict['label']} вероятность стороннего софта "
            f"({verdict['probability']}%)`{reason_text}"
        )

    def add_anticheat_check_fields(self, embed: discord.Embed, stats: dict[str, Any] | None) -> None:
        if stats is None:
            self.add_limited_field(
                embed,
                "Античит-сводка",
                (
                    "Расширенная статистика недоступна. Сейчас виден только бан-статус.\n"
                    "Для нормальной оценки нужны ADR, KDA, убийства в голову, рейтинг и последние матчи."
                ),
                inline=False,
            )
            return

        overall = self.get_pubglooker_overall_stats(stats)
        ranked = self.get_mapping(stats.get("latest_stats")) or self.get_mapping(stats.get("ranked_overall_stats"))
        matches = self.get_supported_match_history(stats)
        weapons = self.get_sequence(stats.get("weapon_breakdown"))

        kills = self.to_float(overall.get("kills"))
        headshots = self.to_float(overall.get("headshot_kills"))
        hs_rate = None if not kills else (headshots or 0) / kills * 100
        adr = self.to_float(overall.get("avg_damage"))
        kda = self.to_float(overall.get("kda"))
        overall_win_rate = self.to_float(overall.get("win_rate"))
        longest_kill = self.to_float(overall.get("longest_kill"))
        ranked_adr = self.to_float(ranked.get("avg_damage"))
        ranked_kda = self.to_float(ranked.get("kda"))
        ranked_win_rate = self.to_float(ranked.get("win_rate"))
        self.add_limited_field(
            embed,
            "Античит-сводка",
            "Ключевые показатели для ручной оценки подозрительности игрока.",
            inline=False,
        )
        self.add_limited_field(
            embed,
            "Все режимы",
            (
                f"Матчи: `{self.format_number(overall.get('rounds_played'))}`\n"
                f"{self.build_anticheat_metric_line('Винрейт', overall_win_rate, 20, 35, percent=True)}\n"
                f"{self.build_anticheat_metric_line('ADR', adr, 450, 650)}\n"
                f"{self.build_anticheat_metric_line('KDA', kda, 4.0, 6.5, digits=2)}"
            ),
            inline=True,
        )

        if ranked:
            self.add_limited_field(
                embed,
                "Рейтинг",
                (
                    f"Ранг: `{ranked.get('tier') or '—'}`\n"
                    f"RP: `{self.format_number(ranked.get('rank_points'))}` | "
                    f"матчи: `{self.format_number(ranked.get('rounds_played'))}`\n"
                    f"{self.build_anticheat_metric_line('Винрейт', ranked_win_rate, 25, 40, percent=True)}\n"
                    f"{self.build_anticheat_metric_line('ADR', ranked_adr, 450, 650)}\n"
                    f"{self.build_anticheat_metric_line('KDA', ranked_kda, 4.0, 6.5, digits=2)}"
                ),
                inline=True,
            )
        else:
            self.add_limited_field(embed, "Рейтинг", "Нет ранговой статистики.", inline=True)

        self.add_limited_field(
            embed,
            "Стрельба",
            (
                f"Убийства в голову: `{self.format_percent(hs_rate)}`\n"
                f"Дальнее убийство: `{self.format_number(longest_kill, 1)}m`\n"
                f"Всего убийств: `{self.format_number(kills)}`"
            ),
            inline=True,
        )

        recent_lines = []
        for raw_match in matches[:3]:
            match = self.get_mapping(raw_match)
            if "placement" not in match:
                continue
            map_name = self.clean_map_name(match.get("map_name"))
            recent_lines.append(
                f"`#{self.format_number(match.get('placement'))}` {map_name}: "
                f"`{self.format_number(match.get('kills'))}` убийств, "
                f"`{self.format_number(match.get('damage_dealt'), 0)}` урона"
            )
        self.add_limited_field(
            embed,
            "Последние матчи",
            "\n".join(recent_lines) if recent_lines else "Нет разобранных последних матчей.",
            inline=False,
        )

        weapon_lines = []
        for raw_weapon in weapons[:5]:
            weapon = self.get_mapping(raw_weapon)
            weapon_lines.append(
                f"`{self.clean_weapon_name(weapon.get('weapon_id'))}` - "
                f"{self.format_number(weapon.get('kills'))} убийств"
            )
        self.add_limited_field(
            embed,
            "Недавнее оружие",
            "\n".join(weapon_lines) if weapon_lines else "Нет данных по оружию.",
            inline=True,
        )

        flags = self.build_pubglooker_flags_value(stats)
        self.add_limited_field(embed, "Сигналы", flags, inline=True)

    def build_pubglooker_total_value(self, stats: dict[str, Any]) -> str:
        overall = self.get_pubglooker_overall_stats(stats)
        if not overall:
            return "Нет общей статистики."

        kills = self.to_float(overall.get("kills"))
        headshots = self.to_float(overall.get("headshot_kills"))
        hs_rate = None if not kills else (headshots or 0) / kills * 100
        if stats.get("source") == "pubg_api":
            return (
                f"Итог: {self.format_metric('Матчи', overall.get('rounds_played'))} | "
                f"{self.format_metric('Победы', overall.get('wins'))} | "
                f"{self.format_percent_metric('% Побед', overall.get('win_rate'))}\n"
                f"Бой: K/A/D `{self.format_number(overall.get('kills'))}`/"
                f"`{self.format_number(overall.get('assists'))}`/"
                f"`{self.format_number(overall.get('deaths'))}` | "
                f"KDA `{self.format_number(overall.get('kda'), 2)}` | "
                f"ADR `{self.format_number(overall.get('avg_damage'), 1)}`\n"
                f"Урон: Всего `{self.format_number(overall.get('damage_dealt'))}` | "
                f"DBNO `{self.format_number(overall.get('dbnos'))}` | "
                f"HS `{self.format_number(overall.get('headshot_kills'))}` ({self.format_percent(hs_rate)})\n"
                f"Выживание: Топ-10 `{self.format_number(overall.get('top10s'))}` | "
                f"Время `{self.format_duration(overall.get('time_survived'))}` | "
                f"Дальнее убийство `{self.format_number(overall.get('longest_kill'), 1)}m`\n"
                f"Поддержка: Поднятия `{self.format_number(overall.get('revives'))}` | "
                f"Лечение `{self.format_number(overall.get('heals'))}` | "
                f"Бусты `{self.format_number(overall.get('boosts'))}`"
            )
        return (
            f"Матчи: `{self.format_number(overall.get('rounds_played'))}`\n"
            f"Победы: `{self.format_number(overall.get('wins'))}` | Процент побед: `{self.format_percent(overall.get('win_rate'))}`\n"
            f"Убийства: `{self.format_number(overall.get('kills'))}` | K/D/A: `{self.format_number(overall.get('kda'), 2)}`\n"
            f"ADR: `{self.format_number(overall.get('avg_damage'), 1)}` | HS: `{self.format_percent(hs_rate)}`"
        )

    def build_pubglooker_ranked_value(self, stats: dict[str, Any]) -> str:
        latest = self.get_mapping(stats.get("latest_stats"))
        ranked = self.get_mapping(stats.get("ranked_overall_stats"))
        if not latest and not ranked:
            return "Нет рейтинговой статистики."

        tier = latest.get("tier") or latest.get("current_tier") or "—"
        sub_tier = latest.get("current_sub_tier")
        if isinstance(sub_tier, str) and sub_tier and tier != "—":
            tier = f"{tier} {sub_tier}"

        season = stats.get("season_display_name") if isinstance(stats.get("season_display_name"), str) else "Последний сезон"
        if stats.get("source") == "pubg_api":
            best_tier = ranked.get("best_tier") or latest.get("best_tier")
            best_points = ranked.get("best_rank_points") or latest.get("best_rank_points")
            best_line = ""
            if best_tier and best_tier != "—":
                best_line = f"\nПик: `{best_tier}` | RP `{self.format_number(best_points)}`"
            return (
                f"{season}: `{tier}` | RP `{self.format_number(latest.get('rank_points') or ranked.get('rank_points'))}`"
                f"{best_line}\n"
                f"Итог: Матчи `{self.format_number(latest.get('rounds_played') or ranked.get('rounds_played'))}` | "
                f"Победы `{self.format_number(latest.get('wins') or ranked.get('wins'))}` | "
                f"Доля побед `{self.format_percent(latest.get('win_rate') or ranked.get('win_rate'))}` | "
                f"Топ-10 `{self.format_percent(latest.get('top10_ratio') or ranked.get('top10_ratio'))}`\n"
                f"Бой: K/A/DBNO `{self.format_number(latest.get('kills') or ranked.get('kills'))}`/"
                f"`{self.format_number(latest.get('assists') or ranked.get('assists'))}`/"
                f"`{self.format_number(latest.get('dbnos') or ranked.get('dbnos'))}` | "
                f"KDA `{self.format_number(latest.get('kda') or ranked.get('kda'), 2)}`\n"
                f"Среднее: ADR `{self.format_number(latest.get('avg_damage') or ranked.get('avg_damage'), 1)}` | "
                f"Место `#{self.format_number(latest.get('avg_rank') or ranked.get('avg_rank'), 1)}` | "
                f"Выжил `{self.format_duration(latest.get('avg_survival_time') or ranked.get('avg_survival_time'))}`"
            )
        return (
            f"{season}: `{tier}` | RP: `{self.format_number(latest.get('rank_points') or ranked.get('peak_rp'))}`\n"
            f"Матчи: `{self.format_number(latest.get('rounds_played') or ranked.get('rounds_played'))}` | "
            f"Победы: `{self.format_number(latest.get('wins') or ranked.get('wins'))}`\n"
            f"Убийства: `{self.format_number(latest.get('kills') or ranked.get('kills'))}` | "
            f"K/D/A: `{self.format_number(latest.get('kda') or ranked.get('kda'), 2)}` | "
            f"ADR: `{self.format_number(latest.get('avg_damage') or ranked.get('avg_damage'), 1)}`"
        )

    def build_pubglooker_recent_matches_value(self, stats: dict[str, Any]) -> str:
        matches = self.get_supported_match_history(stats, 3)
        if not matches:
            return "Нет последних матчей."

        lines = []
        for index, raw_match in enumerate(matches, start=1):
            match = self.get_mapping(raw_match)
            match_id = match.get("id")
            match_date = str(match.get("created_at") or match.get("match_date") or "")[:16] or "—"
            mode = str(match.get("game_mode") or "—")
            place = self.format_number(match.get("placement"))
            kills = self.format_number(match.get("kills"))
            damage = self.format_number(match.get("damage_dealt"), 0)
            if isinstance(match_id, str) and match_id and "placement" not in match:
                lines.append(f"`{index}.` `{self.short_identifier(match_id, 8, 6)}`")
            else:
                lines.append(
                    f"`{index}.` `{self.clean_map_name(match.get('map_name'))}` #{place} | "
                    f"{kills} убийств | {damage} урона | `{mode}`"
                )
        return "\n".join(lines)

    def build_pubglooker_weapons_value(self, stats: dict[str, Any]) -> str:
        weapons = self.get_sequence(stats.get("weapon_breakdown"))[:3]
        if not weapons:
            return "Нет данных по оружию."

        lines = []
        for raw_weapon in weapons:
            weapon = self.get_mapping(raw_weapon)
            if stats.get("source") == "pubg_api":
                lines.append(
                    f"`{self.clean_weapon_name(weapon.get('weapon_id'))}`: "
                    f"{self.format_number(weapon.get('kills'))} убийств, "
                    f"{self.format_number(weapon.get('damage'), 0)} урона, "
                    f"{self.format_number(weapon.get('matches'))} матчей"
                )
                continue
            lines.append(
                f"`{self.clean_weapon_name(weapon.get('weapon_id'))}`: "
                f"{self.format_number(weapon.get('kills'))} убийств, "
                f"ур. {self.format_number(weapon.get('level'))}"
            )
        return "\n".join(lines)

    def add_pubglooker_stats_fields(self, embed: discord.Embed, stats: dict[str, Any] | None) -> None:
        if stats is None:
            return

        embed.add_field(
            name="Статистика PUBG API",
            value=self.build_pubglooker_total_value(stats),
            inline=False,
        )

    def build_pubglooker_stats_embed(self, player: str, stats: dict[str, Any]) -> discord.Embed:
        player_data = self.get_pubglooker_player_data(stats)
        profile_player = self.get_pubglooker_player_name(player, stats)
        ban_status = self.format_pubglooker_ban_status(player_data.get("ban_type"))
        updated_at = self.format_pubglooker_updated_at(player_data.get("last_fetched_at"))

        embed = self.build_pubglooker_base_embed(player, stats, "Обзор")
        self.add_limited_field(embed, "Игрок", f"`{profile_player}`", inline=True)
        self.add_limited_field(embed, "Бан-статус", self.format_status_value(ban_status), inline=True)
        self.add_limited_field(embed, "Обновлено", updated_at, inline=True)
        self.add_limited_field(embed, "Профиль", self.build_pubglooker_identity_value(stats))
        self.add_limited_field(embed, "Общая статистика", self.build_pubglooker_total_value(stats))
        self.add_limited_field(embed, "Рейтинг сейчас", self.build_pubglooker_ranked_value(stats))
        if stats.get("source") == "pubg_api":
            self.add_limited_field(embed, "Последние матчи", self.build_pubglooker_recent_matches_value(stats))
        self.add_limited_field(embed, "Источник", "Официальный PUBG API", inline=True)
        self.add_limited_field(embed, "Мастерство выживания", self.build_pubglooker_survival_value(stats))
        self.add_limited_field(embed, "Сигналы", self.build_pubglooker_flags_value(stats))
        return self.finish_pubglooker_embed(embed)

    def build_pubglooker_unavailable_embed(self, player: str) -> discord.Embed:
        profile_url = self.build_pubglooker_profile_url(player)
        if PUBG_OFFICIAL_API_KEY:
            description = self.get_pubg_api_error_description()
        else:
            description = (
                "Официальный PUBG API ключ не настроен. "
                "Другие сайты для сбора статистики бот не использует."
            )
        embed = self.build_base_embed(
            title="Статистика недоступна",
            description=description,
            color=discord.Color.orange(),
            url=profile_url,
        )
        embed.add_field(name="Игрок", value=f"`{player}`", inline=True)
        embed.add_field(name="Профиль", value=f"[Открыть профиль]({profile_url})", inline=False)
        embed.add_field(name="Бан-статус", value="Проверка через PUBG Ban Checker работает отдельно.", inline=False)
        kind = str(self.pubg_api_last_error.get("kind") or "").strip()
        if kind:
            next_step = {
                "missing_key": "Добавьте `PUBG_API_KEY` в окружение и перезапустите бота.",
                "auth": "Проверьте, что ключ PUBG API активен и подходит для текущего окружения.",
                "rate_limited": "Подождите до сброса лимита и повторите запрос.",
                "not_found": "Проверьте ник и платформу. Сейчас бот работает со Steam/PC профилями.",
                "transport": "Повторите позже: возможна временная проблема сети или API.",
                "bad_response": "Повторите позже: API вернул неожиданный формат ответа.",
            }.get(kind)
            if next_step:
                embed.add_field(name="Что сделать", value=next_step, inline=False)
        return embed

    def build_pubglooker_ranked_embed(self, player: str, stats: dict[str, Any]) -> discord.Embed:
        embed = self.build_pubglooker_base_embed(player, stats, "Рейтинг")
        self.add_limited_field(embed, "Текущий рейтинг", self.build_pubglooker_ranked_value(stats))

        if stats.get("source") == "pubg_api":
            history = self.get_sequence(stats.get("full_history_stats"))[:PUBG_RANKED_HISTORY_LIMIT]
            if not history:
                self.add_limited_field(embed, "История сезонов", "Нет истории рейтинга по доступным сезонам.")
                return self.finish_pubglooker_embed(embed)

            lines = []
            for raw_season in history:
                season = self.get_mapping(raw_season)
                season_label = str(season.get("season_display_name") or "Season")
                tier = season.get("tier") or "—"
                lines.append(
                    f"{season_label} - `{tier}` | RP `{self.format_number(season.get('rank_points'))}`\n"
                    f"Матчи `{self.format_number(season.get('rounds_played'))}` | "
                    f"Победы `{self.format_percent(season.get('win_rate'))}` | "
                    f"KDA `{self.format_number(season.get('kda'), 2)}` | "
                    f"ADR `{self.format_number(season.get('avg_damage'), 1)}`"
                )
            self.add_limited_field(embed, "История сезонов", "\n".join(lines))
            return self.finish_pubglooker_embed(embed)

        history = sorted(self.get_sequence(stats.get("full_history_stats")), key=self.season_sort_key, reverse=True)[:5]
        if not history:
            self.add_limited_field(embed, "История сезонов", "Нет истории рейтинговых сезонов.")
            return self.finish_pubglooker_embed(embed)

        lines = []
        for raw_season in history:
            season = self.get_mapping(raw_season)
            season_id = str(season.get("season_id") or "Season")
            season_label = season_id.rsplit("-", 1)[-1]
            if season_label.isdigit():
                season_label = f"Season {int(season_label):02d}"
            tier = season.get("tier") or "—"
            rank = self.format_number(season.get("player_rank"))
            lines.append(
                f"`{season_label}` {tier}, RP `{self.format_number(season.get('points'))}`, "
                f"место `#{rank}`, K/D/A `{self.format_number(season.get('kda'), 2)}`, "
                f"ADR `{self.format_number(season.get('avg_damage'), 1)}`"
            )
        self.add_limited_field(embed, "История сезонов", "\n".join(lines))
        return self.finish_pubglooker_embed(embed)

    def build_pubglooker_matches_embed(self, player: str, stats: dict[str, Any]) -> discord.Embed:
        embed = self.build_pubglooker_base_embed(player, stats, "Матчи")
        matches = self.get_supported_match_history(stats, 5)
        if not matches:
            self.add_limited_field(embed, "Последние матчи", "Нет последних матчей.")
            return self.finish_pubglooker_embed(embed)

        for index, raw_match in enumerate(matches, start=1):
            match = self.get_mapping(raw_match)
            match_id = match.get("id")
            if isinstance(match_id, str) and match_id and "placement" not in match:
                self.add_limited_field(embed, f"Матч {index}", f"`{match_id}`")
                continue
            match_date = str(match.get("created_at") or match.get("match_date") or "")[:16] or "—"
            raw_teammates = match.get("teammates")
            teammates = self.get_sequence(raw_teammates) or self.parse_name_list(raw_teammates)
            teammate_text = ", ".join(teammates[:3]) if teammates else "—"
            telemetry = self.get_mapping(match.get("telemetry"))
            death_by = telemetry.get("death_by")
            death_weapon = telemetry.get("death_weapon")
            death_line = f"{death_by or '—'} / {death_weapon or match.get('death_type') or '—'}"
            value = (
                f"Матч: `{self.clean_map_name(match.get('map_name'))}` | `{match.get('game_mode') or '—'}` | "
                f"место `#{self.format_number(match.get('placement'))}`\n"
                f"Бой: K/A/урон `{self.format_number(match.get('kills'))}`/"
                f"`{self.format_number(match.get('assists'))}`/"
                f"`{self.format_number(match.get('damage_dealt'))}` | DBNO `{self.format_number(match.get('dbnos'))}`\n"
                f"Выживание: `{self.format_duration(match.get('time_survived'))}` | смерть `{death_line}`\n"
                f"Движение: пешком `{self.format_number(match.get('walk_distance'))}m`, "
                f"на транспорте `{self.format_number(match.get('ride_distance'))}m`\n"
                f"Тиммейты: `{teammate_text}`\n"
                f"ID: `{self.short_identifier(match_id)}`"
            )
            self.add_limited_field(embed, f"{index}. {match_date}", value)
        return self.finish_pubglooker_embed(embed)

    def build_pubglooker_teammates_embed(self, player: str, stats: dict[str, Any]) -> discord.Embed:
        embed = self.build_pubglooker_base_embed(player, stats, "Тиммейты")
        teammates = self.get_sequence(stats.get("teammate_stats"))[:8]
        tiers = self.get_mapping(stats.get("teammate_tiers"))
        if not teammates:
            self.add_limited_field(embed, "Топ тиммейты", "Нет данных по тиммейтам.")
            return self.finish_pubglooker_embed(embed)

        lines = []
        for raw_teammate in teammates:
            teammate = self.get_mapping(raw_teammate)
            name = str(teammate.get("name") or "unknown")
            if stats.get("source") == "pubg_api":
                lines.append(
                    f"`{name}` - вместе `{self.format_number(teammate.get('match_count'))}` матч., "
                    f"убийства игрока `{self.format_number(teammate.get('kills_with'))}`"
                )
                continue
            tier_data = self.get_mapping(tiers.get(name))
            tier = tier_data.get("tier") or "—"
            sub_tier = tier_data.get("sub_tier")
            if sub_tier and tier != "—":
                tier = f"{tier} {sub_tier}"
            lines.append(
                f"`{name}`: {self.format_number(teammate.get('match_count'))} матчей, "
                f"ранг `{tier}`, бан `{self.localize_status(self.format_pubglooker_ban_status(teammate.get('ban_type')))}`"
            )
        self.add_limited_field(embed, "Топ тиммейты", "\n".join(lines))
        return self.finish_pubglooker_embed(embed)

    def build_pubglooker_weapons_embed(self, player: str, stats: dict[str, Any]) -> discord.Embed:
        embed = self.build_pubglooker_base_embed(player, stats, "Оружие")
        weapons = self.get_sequence(stats.get("weapon_breakdown"))[:8]
        if not weapons:
            self.add_limited_field(embed, "Топ оружия", "Нет данных по оружию.")
            return self.finish_pubglooker_embed(embed)

        lines = []
        for raw_weapon in weapons:
            weapon = self.get_mapping(raw_weapon)
            if stats.get("source") == "pubg_api":
                lines.append(
                    f"`{self.clean_weapon_name(weapon.get('weapon_id'))}` - "
                    f"убийства `{self.format_number(weapon.get('kills'))}`, "
                    f"урон `{self.format_number(weapon.get('damage'), 0)}`, "
                    f"матч. `{self.format_number(weapon.get('matches'))}`"
                )
                continue
            kills = self.to_float(weapon.get("kills"))
            headshots = self.to_float(weapon.get("headshots"))
            hs_rate = None if not kills else (headshots or 0) / kills * 100
            lines.append(
                f"`{self.clean_weapon_name(weapon.get('weapon_id'))}`: "
                f"{self.format_number(weapon.get('kills'))} убийств, "
                f"HS `{self.format_percent(hs_rate)}`, "
                f"дальн. `{self.format_number(weapon.get('longest_kill_m'))}m`, "
                f"урон `{self.format_number(weapon.get('damage_dealt'))}`, "
                f"ур. `{self.format_number(weapon.get('level'))}`"
            )
        self.add_limited_field(embed, "Топ оружия", "\n".join(lines))
        return self.finish_pubglooker_embed(embed)

    def build_pubglooker_maps_embed(self, player: str, stats: dict[str, Any]) -> discord.Embed:
        embed = self.build_pubglooker_base_embed(player, stats, "Карты")
        maps = [
            self.get_mapping(raw_map)
            for raw_map in self.get_sequence(stats.get("map_performance"))
            if self.is_supported_map_name(self.get_mapping(raw_map).get("map_name"))
        ][:6]
        if maps:
            lines = []
            for raw_map in maps:
                map_data = self.get_mapping(raw_map)
                lines.append(
                    f"`{self.clean_map_name(map_data.get('map_name'))}` - "
                    f"матчей `{self.format_number(map_data.get('matches'))}`, "
                    f"WR `{self.format_percent(map_data.get('win_rate'))}`, "
                    f"убийства `{self.format_number(map_data.get('avg_kills'), 1)}`, "
                    f"ADR `{self.format_number(map_data.get('avg_damage'), 1)}`"
                )
            self.add_limited_field(embed, "Карты", "\n".join(lines))
        else:
            self.add_limited_field(embed, "Карты", "Нет данных по картам.")

        pattern = self.get_mapping(stats.get("play_pattern"))
        if pattern:
            peak_hour = self.format_number(pattern.get("peak_hour"))
            self.add_limited_field(
                embed,
                "Паттерн игры",
                (
                    f"Пиковый час: `{peak_hour}:00`\n"
                    f"Матчи за 7 дней: `{self.format_number(pattern.get('matches_last_7d'))}`\n"
                    f"Выходные: `{self.format_percent(pattern.get('weekend_pct'))}` | "
                    f"Выборка: `{self.format_number(pattern.get('sample'))}` матчей"
                ),
            )
        return self.finish_pubglooker_embed(embed)

    def build_message_embed(
        self,
        title: str,
        description: str,
        color: discord.Color | None = None,
    ) -> discord.Embed:
        return self.build_base_embed(title, description, color or discord.Color.blurple())

    def get_error_next_step(self, description: str) -> str:
        normalized = description.lower()
        if "лимит" in normalized:
            return "Удалите игрока из списка слежки и повторите действие."
        if "ник" in normalized:
            return "Введите PUBG ник без лишних пробелов и проверьте раскладку."
        if "слеж" in normalized and ("не найден" in normalized or "нет актив" in normalized):
            return "Обновите список слежки или добавьте игрока заново."
        if "раздел статистики" in normalized:
            return "Вернитесь к статистике игрока и откройте раздел еще раз."
        if "платформ" in normalized:
            return "Сейчас бот работает только со Steam/PC профилями."
        return "Повторите действие через несколько секунд. Если ошибка повторяется, откройте `/pubg` и попробуйте из меню."

    def build_error_embed(self, description: str, next_step: str | None = None) -> discord.Embed:
        embed = self.build_base_embed("Не удалось выполнить действие", description, discord.Color.red())
        embed.add_field(name="Что сделать", value=next_step or self.get_error_next_step(description), inline=False)
        return embed

    def build_success_embed(self, description: str) -> discord.Embed:
        return self.build_message_embed("PUBG Center", description, discord.Color.green())

    def build_player_not_found_embed(self, player: str, platform: str) -> discord.Embed:
        embed = self.build_base_embed(
            title="Игрок не найден",
            description=f"Игрок `{player}` не найден на платформе `{platform}`.",
            color=discord.Color.orange(),
        )
        embed.add_field(name="Игрок", value=f"`{player}`", inline=True)
        embed.add_field(name="Платформа", value=f"`{platform}`", inline=True)
        embed.add_field(
            name="Что проверить",
            value=(
                "Ник должен совпадать с PUBG профилем.\n"
                "Бот сейчас проверяет только Steam/PC игроков.\n"
                "Уберите лишние пробелы и попробуйте еще раз."
            ),
            inline=False,
        )
        if PUBG_PLAYER_NOT_FOUND_IMAGE_PATH.exists():
            embed.set_thumbnail(url="attachment://player-not-found.png")
        return embed

    def build_status_unavailable_embed(self, player: str, platform: str) -> discord.Embed:
        embed = self.build_base_embed(
            title="Проверка недоступна",
            description="Сервис проверки не вернул понятный бан-статус. Игрок не добавлен в слежку.",
            color=discord.Color.dark_grey(),
        )
        embed.add_field(name="Игрок", value=f"`{player}`", inline=True)
        embed.add_field(name="Платформа", value=f"`{platform}`", inline=True)
        embed.add_field(
            name="Что сделать",
            value="Повторите проверку позже. Если статистика игрока открывается, можно попробовать ручную проверку через `/pubg`.",
            inline=False,
        )
        return embed

    def build_ban_embed(
        self,
        player: str,
        platform: str,
        status: str | None,
        looker_stats: dict[str, Any] | None = None,
        anticheat_loading: bool = False,
        anticheat_steps: list[str] | None = None,
        anticheat_current_step: str | None = None,
    ) -> discord.Embed:
        embed = self.build_base_embed(
            title=f"{player} | Проверка",
            description=(
                f"Игрок: `{player}`\n"
                f"{self.build_pubglooker_short_survival_line(looker_stats)}"
                f"Платформа: `{platform}`\n"
                f"Состояние: `{self.format_status_summary(status, 'Не удалось получить статус')}`\n"
                f"{self.build_anticheat_verdict_line(looker_stats, status=status, loading=anticheat_loading)}"
            ),
            color=self.get_status_color(status),
        )
        if anticheat_loading:
            anticheat_steps = anticheat_steps or []
            self.add_limited_field(
                embed,
                "Античит-сводка",
                (
                    "Бан-статус загружен. Античит-сводка догружается в фоне.\n\n"
                    f"{self.build_anticheat_progress_value(anticheat_steps, anticheat_current_step)}"
                ),
                inline=False,
            )
            if anticheat_current_step:
                self.add_limited_field(embed, "Текущий этап", anticheat_current_step, inline=False)
        else:
            self.add_anticheat_check_fields(embed, looker_stats)
        if looker_stats is not None:
            embed.url = self.get_pubglooker_profile_link(looker_stats, player)
        self.attach_status_image(embed, status)
        return embed

    def build_menu_embed(self) -> discord.Embed:
        embed = self.build_base_embed(
            title="PUBG Center",
            description=(
                "Проверяй бан-статус, открывай статистику и веди короткий список слежки "
                "без лишних команд."
            ),
            color=discord.Color.blurple(),
        )
        embed.add_field(name="Проверка", value="Разовый бан-статус игрока.", inline=True)
        embed.add_field(name="Статистика", value="Матчи, рейтинг, карты, оружие и тиммейты.", inline=True)
        embed.add_field(
            name="Отслеживание",
            value=f"До {PUBG_MAX_WATCHES_PER_USER} игроков, подписки на бан и умный список подозрительных.",
            inline=False,
        )
        embed.add_field(name="Команда", value="Главное меню: `/pubg`.", inline=False)
        return embed

    async def build_control_panel_embed(self, user_id: int) -> discord.Embed:
        profile = await self.get_saved_profile(user_id)
        watches = await self.get_user_watches(user_id)
        profile_text = f"`{profile}`" if profile else "не задан"
        embed = self.build_base_embed(
            title="PUBG Center",
            description="Панель управления профилем, проверками и слежкой.",
            color=discord.Color.blurple(),
            url=self.build_pubglooker_profile_url(profile) if profile else None,
        )
        embed.add_field(name="Профиль", value=profile_text, inline=True)
        embed.add_field(name="Отслеживание", value=f"`{len(watches)}/{PUBG_MAX_WATCHES_PER_USER}` игроков", inline=True)
        embed.add_field(name="Проверка", value=f"Каждые `{PUBG_CHECK_INTERVAL_HOURS}` часов", inline=True)
        embed.add_field(name="Главная команда", value="Открыть эту панель: `/pubg`.", inline=False)
        if PUBG_MENU_IMAGE_PATH.exists():
            embed.set_image(url="attachment://pubg_ban_menu.png")
        return embed

    def build_check_panel_embed(
        self,
        profile: str | None,
        killers: list[PubgRecentKiller],
        *,
        is_refreshing: bool = False,
    ) -> discord.Embed:
        if not profile:
            embed = self.build_base_embed(
                title="Проверка игрока",
                description="Сохрани PUBG профиль, чтобы здесь появился список игроков, которые убивали тебя в последних матчах.",
                color=discord.Color.orange(),
            )
            embed.add_field(name="Ручная проверка", value="Можно проверить любой ник вручную.", inline=False)
            embed.add_field(name="Профиль", value="Сохранённый ник включает список недавних убийц.", inline=False)
            return embed

        embed = self.build_base_embed(
            title="Проверка игрока",
            description=f"Сохранённый профиль: `{profile}`.",
            color=discord.Color.blurple(),
            url=self.build_pubglooker_profile_url(profile),
        )
        if not PUBG_OFFICIAL_API_KEY:
            embed.add_field(
                name="Недавние убийцы",
                value="Для списка нужен `PUBG_API_KEY`. Ручная проверка работает без него.",
                inline=False,
            )
            return embed

        if not killers:
            value = (
                "Загружаю список в фоне. Ручная проверка доступна без ожидания."
                if is_refreshing
                else "Пока нет данных по последним матчам. Можно обновить список или проверить ник вручную."
            )
            embed.add_field(
                name="Недавние убийцы",
                value=value,
                inline=False,
            )
            return embed

        lines = []
        for index, killer in enumerate(killers[:PUBG_RECENT_KILLER_SUGGESTION_LIMIT], start=1):
            details = []
            if killer["match_count"] > 1:
                details.append(f"{killer['match_count']} раз")
            if killer["weapon"]:
                details.append(self.clean_weapon_name(killer["weapon"]))
            if killer["map_name"]:
                details.append(self.clean_map_name(killer["map_name"]))
            suffix = f" — {', '.join(details)}" if details else ""
            lines.append(f"`{index}.` `{killer['name']}`{suffix}")

        embed.add_field(
            name="Кто убивал вас в последних матчах" + (" · обновляется" if is_refreshing else ""),
            value="\n".join(lines),
            inline=False,
        )
        embed.add_field(name="Проверка", value="Выбери игрока из списка или введи ник вручную.", inline=False)
        return embed

    def build_profile_panel_embed(self, player: str | None) -> discord.Embed:
        if not player:
            return self.build_base_embed(
                title="Профиль PUBG",
                description="Сохрани ник, чтобы быстрые действия в панели работали без ввода.",
                color=discord.Color.orange(),
            )

        embed = self.build_base_embed(
            title="Профиль PUBG",
            description=f"Сохранённый ник: `{player}`.",
            color=discord.Color.blurple(),
            url=self.build_pubglooker_profile_url(player),
        )
        embed.add_field(name="Доступно", value="Проверка, статистика и слежка работают без повторного ввода ника.", inline=False)
        return embed

    def build_profile_required_embed(self) -> discord.Embed:
        embed = self.build_base_embed(
            title="Профиль не задан",
            description="Сначала сохрани PUBG ник. После этого быстрые действия будут работать без ввода.",
            color=discord.Color.orange(),
        )
        embed.add_field(name="Что сделать", value="Открой раздел профиля и укажи Steam/PC ник.", inline=False)
        return embed

    def build_watch_added_embed(
        self,
        player: str,
        platform: str,
        status: str | None,
        updated: bool = False,
        watch_type: str = "manual",
    ) -> discord.Embed:
        duration_days = self.get_watch_duration_days(watch_type)
        mode_label = {
            "manual": "обычная слежка",
            "ban_subscription": "подписка на бан",
            "smart": "умное отслеживание",
        }.get(watch_type, "обычная слежка")
        embed = self.build_base_embed(
            title="Слежка обновлена" if updated else "Слежка добавлена",
            description=(
                f"Игрок: `{player}`\n"
                f"Платформа: `{platform}`\n"
                f"Состояние: `{self.format_status_summary(status, 'Не удалось получить статус')}`\n"
                f"Режим: `{mode_label}`\n"
                f"Проверка: каждые `{PUBG_CHECK_INTERVAL_HOURS}` часов, срок `{duration_days}` дней"
            ),
            color=self.get_status_color(status),
        )
        self.attach_status_image(embed, status)
        return embed

    def build_watch_removed_embed(self, player: str) -> discord.Embed:
        return self.build_success_embed(f"Удалил `{player}` из PUBG-проверки.")

    def build_expired_watch_embed(self, player: str) -> discord.Embed:
        return self.build_message_embed(
            "Слежка завершена",
            f"Слежка за игроком `{player}` закончилась и была удалена.",
            discord.Color.orange(),
        )

    def build_smart_watch_result_embed(self, result: dict[str, Any]) -> discord.Embed:
        profile_player = result.get("profile_player") or "профиль"
        if not result.get("api_available", True):
            return self.build_error_embed("Для умного отслеживания нужен `PUBG_API_KEY`: без него бот не видит последние матчи.")

        added = self.get_sequence(result.get("added"))
        updated = self.get_sequence(result.get("updated"))
        skipped = self.get_sequence(result.get("skipped"))
        limit_reached = bool(result.get("limit_reached"))
        color = discord.Color.green() if added or updated else discord.Color.orange()
        embed = self.build_base_embed(
            title="Умное отслеживание",
            description=f"Проверил недавних убийц профиля `{profile_player}` и добавил игроков с высоким риском.",
            color=color,
        )
        embed.add_field(
            name="Добавлено",
            value=", ".join(f"`{name}`" for name in added) if added else "Новых игроков нет.",
            inline=False,
        )
        if updated:
            embed.add_field(name="Обновлено", value=", ".join(f"`{name}`" for name in updated), inline=False)
        if skipped:
            embed.add_field(
                name="Пропущено",
                value="Не удалось получить понятный бан-статус: " + ", ".join(f"`{name}`" for name in skipped[:5]),
                inline=False,
            )
        if limit_reached:
            embed.add_field(
                name="Лимит",
                value=f"Список заполнен: максимум `{PUBG_MAX_WATCHES_PER_USER}` игроков. Удали лишних и запусти снова.",
                inline=False,
            )
        if not added and not updated and not skipped and not limit_reached:
            embed.add_field(
                name="Результат",
                value=f"Среди последних убийц нет игроков с оценкой от `{PUBG_SMART_WATCH_THRESHOLD}%`.",
                inline=False,
            )
        return embed

    def build_ban_notification_embed(self, player: str, status: str) -> discord.Embed:
        embed = self.build_base_embed(
            title="Обнаружен бан",
            description=(
                f"Игрок: `{player}`\n"
                f"Состояние: `{self.format_status_summary(status)}`"
            ),
            color=self.get_status_color(status),
        )
        self.attach_status_image(embed, status)
        return embed

    def build_watch_menu_embed(self) -> discord.Embed:
        embed = self.build_base_embed(
            title="Отслеживание банов",
            description=(
                "Добавляй игроков в список, включай умное отслеживание по последним убийцам и удаляй лишние записи."
            ),
            color=discord.Color.blurple(),
        )
        embed.add_field(name="Лимит", value=f"`{PUBG_MAX_WATCHES_PER_USER}` игроков", inline=True)
        embed.add_field(name="Обычный срок", value=f"`{PUBG_WATCH_DURATION_DAYS}` дней", inline=True)
        embed.add_field(name="Подписка", value=f"`{PUBG_BAN_SUBSCRIPTION_DURATION_DAYS}` дней", inline=True)
        embed.add_field(name="Проверка", value=f"Каждые `{PUBG_CHECK_INTERVAL_HOURS}` часов", inline=True)
        embed.add_field(name="Умное отслеживание", value="Берёт подозрительных игроков из твоих последних матчей.", inline=False)
        return embed

    def build_unwatch_select_embed(self) -> discord.Embed:
        return self.build_message_embed(
            "Удалить слежку",
            "Выбери игрока в списке ниже.",
            discord.Color.orange(),
        )

    def build_status_embed(self, items: list[PubgWatchState]) -> discord.Embed:
        if not items:
            return self.build_message_embed(
                "Текущая PUBG-слежка",
                "У тебя нет игроков в PUBG-проверке. Добавь игрока кнопкой ниже или вернись в главное меню.",
                discord.Color.dark_grey(),
            )

        embed = self.build_base_embed(
            title="Текущая PUBG-слежка",
            description=f"Отслеживается {len(items)}/{PUBG_MAX_WATCHES_PER_USER} игроков. Выбери игрока ниже, чтобы открыть детали.",
            color=discord.Color.blurple(),
        )
        for index, item in enumerate(items, start=1):
            status = self.format_status_value(item["last_status"])
            mode = self.get_watch_type_label(item)
            embed.add_field(
                name=f"{index}. {item['player']}",
                value=(
                    f"Режим: `{mode}`\n"
                    f"Статус: {status}\n"
                    f"Последняя проверка: {format_discord_timestamp(item['last_checked'], 'R')}\n"
                    f"Слежка до: {format_discord_timestamp(item['expires_at'], 'f')} ({format_discord_timestamp(item['expires_at'], 'R')})"
                ),
                inline=False,
            )
        return embed

    def build_player_detail_embed(
        self,
        item: PubgWatchState,
        looker_stats: dict[str, Any] | None = None,
        show_anticheat: bool = False,
        anticheat_loading: bool = False,
        anticheat_steps: list[str] | None = None,
        anticheat_current_step: str | None = None,
    ) -> discord.Embed:
        anticheat_verdict_line = self.build_anticheat_verdict_line(
            looker_stats,
            status=item["last_status"],
            loading=anticheat_loading,
            fallback_score=item.get("risk_score", 0),
            fallback_label=item.get("risk_label", ""),
            fallback_reasons=item.get("risk_reasons", []),
        )
        embed = self.build_base_embed(
            title=f"{item['player']} | Слежка",
            description=(
                f"Игрок: `{item['player']}`\n"
                f"Платформа: `{item['platform']}`\n"
                f"Режим: `{self.get_watch_type_label(item)}`\n"
                f"Состояние: `{self.format_status_summary(item['last_status'])}`\n"
                f"{anticheat_verdict_line}\n"
                f"Последняя проверка: {format_discord_timestamp(item['last_checked'], 'R')}"
            ),
            color=self.get_status_color(item["last_status"]),
            url=self.get_pubglooker_profile_link(looker_stats, item["player"]) if looker_stats is not None else None,
        )
        embed.add_field(
            name="Срок слежки",
            value=(
                f"Добавлено: {format_discord_timestamp(item['created_at'], 'f')}\n"
                f"До: {format_discord_timestamp(item['expires_at'], 'f')}"
            ),
            inline=False,
        )
        if self.get_watch_type(item) == "smart":
            reasons = item.get("risk_reasons", [])
            source_player = item.get("source_player") or "твой профиль"
            risk_score = item.get("risk_score", 0)
            risk_label = item.get("risk_label", "")
            self.add_limited_field(
                embed,
                "Почему добавлен",
                (
                    f"Источник: `{source_player}`\n"
                    f"Оценка: `{risk_label or 'повышенная'} вероятность ({risk_score}%)`\n"
                    + ("\n".join(f"- {reason}" for reason in reasons) if reasons else "Статистика выше обычного.")
                ),
                inline=False,
            )
        if anticheat_loading:
            anticheat_steps = anticheat_steps or []
            self.add_limited_field(
                embed,
                "Античит-сводка",
                (
                    "Бан-статус обновлён. Расширенная статистика догружается в фоне.\n\n"
                    f"{self.build_anticheat_progress_value(anticheat_steps, anticheat_current_step)}"
                ),
                inline=False,
            )
            if anticheat_current_step:
                self.add_limited_field(embed, "Текущий этап", anticheat_current_step, inline=False)
        elif show_anticheat or looker_stats is not None:
            self.add_anticheat_check_fields(embed, looker_stats)
        self.attach_status_image(embed, item["last_status"])
        return embed

    def build_help_embed(self) -> discord.Embed:
        embed = self.build_base_embed(
            title="PUBG Center",
            description="Основной способ управления - личное меню `/pubg`.",
            color=discord.Color.blurple(),
        )
        embed.add_field(name="Проверка", value="Разовый бан-статус Steam/PC игрока.", inline=False)
        embed.add_field(name="Статистика", value="Матчи, рейтинг, оружие, карты и тиммейты.", inline=False)
        embed.add_field(
            name="Слежка",
            value=f"До {PUBG_MAX_WATCHES_PER_USER} игроков с проверкой каждые {PUBG_CHECK_INTERVAL_HOURS} часов.",
            inline=False,
        )
        embed.add_field(name="Профиль", value="Сохранённый ник ускоряет личные проверки и статистику.", inline=False)
        embed.add_field(name="Платформа", value="Бот работает только со Steam/PC профилями.", inline=False)
        return embed

    def build_profile_saved_embed(
        self,
        player: str,
        status: str | None = None,
        recent_killers_status: str | None = None,
    ) -> discord.Embed:
        embed = self.build_base_embed(
            title="PUBG профиль сохранён",
            description="Теперь личные действия могут работать без повторного ввода ника.",
            color=self.get_status_color(status) if status else discord.Color.green(),
            url=self.build_pubglooker_profile_url(player),
        )
        embed.add_field(name="Ник", value=f"`{player}`", inline=True)
        if status is not None:
            embed.add_field(name="Бан-статус", value=self.format_status_value(status), inline=True)
        if recent_killers_status:
            embed.add_field(name="Недавние убийцы", value=recent_killers_status, inline=False)
        embed.add_field(name="Доступно", value="Личная проверка, статистика и слежка используют этот ник по умолчанию.", inline=False)
        self.attach_status_image(embed, status)
        return embed

    def build_my_profile_embed(self, player: str | None) -> discord.Embed:
        if not player:
            return self.build_message_embed(
                "PUBG профиль не задан",
                "Сохрани Steam/PC ник в профиле, чтобы личные действия работали без ввода.",
                discord.Color.orange(),
            )

        embed = self.build_base_embed(
            title="Твой PUBG профиль",
            description=f"Сохранённый ник: `{player}`.",
            color=discord.Color.blurple(),
            url=self.build_pubglooker_profile_url(player),
        )
        embed.add_field(name="Доступно", value="Личная проверка, статистика и слежка используют этот ник по умолчанию.", inline=False)
        return embed

    def build_menu_image_embed(self) -> discord.Embed:
        embed = self.build_menu_embed()
        embed.set_image(url="attachment://pubg_ban_menu.png")
        return embed

    def build_watcher_menu_image_embed(self) -> discord.Embed:
        embed = self.build_watch_menu_embed()
        embed.set_image(url="attachment://watcher-menu.png")
        return embed

    async def send_menu_interaction_response(
        self,
        interaction: discord.Interaction,
        view: BanMenuView,
        *,
        ephemeral: bool = False,
    ) -> discord.Message:
        embed = await self.build_control_panel_embed(interaction.user.id)
        await interaction.response.send_message(embed=embed, files=self.build_menu_attachments(), view=view, ephemeral=ephemeral)

        return await interaction.original_response()

    async def delete_previous_menu(self, user_id: int) -> None:
        previous_message = self.last_menu_messages.pop(user_id, None)
        if previous_message is None:
            return

        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            await previous_message.delete()

    async def build_user_status_embed(self, user_id: int) -> discord.Embed:
        async with self.lock:
            items = [item.copy() for item in self.watchlist.get(str(user_id), [])]

        return self.build_status_embed(items)

    async def build_status_result_view(
        self,
        menu_view: BanMenuView,
        player: str,
        platform: str,
        *,
        back_target: str = "main",
        status: str | None = None,
        looker_stats: dict[str, Any] | None = None,
        use_cache: bool = True,
        fetch_stats: bool = True,
    ) -> tuple[discord.Embed, list[discord.File], discord.ui.View, str | None, dict[str, Any] | None]:
        status = status if status is not None else await self.safe_fetch_status(player, platform, use_cache=use_cache)
        if self.is_player_not_found(status):
            return (
                self.build_player_not_found_embed(player, platform),
                self.build_player_not_found_attachments(),
                BanResultView(menu_view, back_target=back_target),
                status,
                looker_stats,
            )

        if status is None or not self.is_trackable_status(status):
            return (
                self.build_status_unavailable_embed(player, platform),
                [],
                BanResultView(menu_view, back_target=back_target),
                status,
                looker_stats,
            )

        if fetch_stats and looker_stats is None and platform == "steam":
            looker_stats = await self.safe_fetch_pubg_stats(player, full=True)

        return (
            self.build_ban_embed(
                player,
                platform,
                status,
                looker_stats=looker_stats,
                anticheat_loading=not fetch_stats and looker_stats is None,
            ),
            self.build_status_attachments(status),
            BanResultView(
                menu_view,
                back_target=back_target,
                watch_player=player,
                watch_platform=platform,
                watch_status=status,
                looker_stats=looker_stats,
            ),
            status,
            looker_stats,
        )

    async def ensure_allowed_interaction(self, interaction: discord.Interaction) -> bool:
        if interaction.guild is None or interaction.guild.id == self.target_guild_id:
            return True

        await interaction.response.send_message(
            "PUBG Center доступен только на основном сервере.",
            ephemeral=True,
        )
        return False

    async def run_quick_check(self, interaction: discord.Interaction, player: str | None) -> None:
        if not await self.ensure_allowed_interaction(interaction):
            return

        if player and player.strip():
            validated_player, error = self.validate_player(player)
            if validated_player is None:
                await interaction.response.send_message(embed=self.build_player_name_error_embed(error), ephemeral=True)
                return

        player = await self.resolve_player_argument(interaction, player)
        if not player:
            await interaction.response.send_message("Укажи ник игрока или сохрани профиль через `/pubg` -> `Профиль`.", ephemeral=True)
            return

        platform = "steam"
        await interaction.response.defer(thinking=True, ephemeral=interaction.guild is not None)
        menu_view = BanMenuView(self, interaction.user.id)
        await interaction.edit_original_response(
            embed=self.build_loading_embed(f"Проверяю бан-статус игрока `{player}`."),
            attachments=[],
            view=None,
        )
        embed, attachments, view, status, _looker_stats = await self.build_status_result_view(
            menu_view,
            player,
            platform,
            back_target="main",
            use_cache=False,
            fetch_stats=False,
        )

        message = await interaction.edit_original_response(embed=embed, attachments=attachments, view=view)
        menu_view.message = message
        if status is not None and self.is_trackable_status(status):
            menu_view.schedule_status_anticheat_refresh(player, platform, status, "main")

    async def run_quick_stats(self, interaction: discord.Interaction, player: str | None) -> None:
        if not await self.ensure_allowed_interaction(interaction):
            return

        if player and player.strip():
            validated_player, error = self.validate_player(player)
            if validated_player is None:
                await interaction.response.send_message(embed=self.build_player_name_error_embed(error), ephemeral=True)
                return

        player = await self.resolve_player_argument(interaction, player)
        if not player:
            await interaction.response.send_message("Укажи ник игрока или сохрани профиль через `/pubg` -> `Профиль`.", ephemeral=True)
            return

        await interaction.response.defer(thinking=True, ephemeral=interaction.guild is not None)
        message = await interaction.edit_original_response(
            embed=self.build_loading_embed(f"Загружаю статистику игрока `{player}`."),
            attachments=[],
            view=None,
        )
        menu_view = BanMenuView(self, interaction.user.id)
        menu_view.message = message
        await menu_view.show_progressive_stats_result(player)

    async def run_quick_watch(self, interaction: discord.Interaction, player: str | None) -> None:
        if not await self.ensure_allowed_interaction(interaction):
            return

        if player and player.strip():
            validated_player, error = self.validate_player(player)
            if validated_player is None:
                await interaction.response.send_message(embed=self.build_player_name_error_embed(error), ephemeral=True)
                return

        player = await self.resolve_player_argument(interaction, player)
        if not player:
            await interaction.response.send_message("Укажи ник игрока или сохрани профиль через `/pubg` -> `Профиль`.", ephemeral=True)
            return

        platform = "steam"
        await interaction.response.defer(thinking=True, ephemeral=interaction.guild is not None)
        menu_view = BanMenuView(self, interaction.user.id)
        await interaction.edit_original_response(
            embed=self.build_loading_embed(f"Проверяю `{player}` перед добавлением в слежку."),
            attachments=[],
            view=None,
        )
        status = await self.safe_fetch_status(player, platform, use_cache=False)
        if status is not None and self.is_trackable_status(status):
            watch_type = "ban_subscription" if self.normalize_status(status) == "not banned" else "manual"
            item, result = await self.add_watch_for_user(
                interaction.user.id,
                player,
                platform,
                status,
                watch_type=watch_type,
            )
            if item is None:
                error_text = (
                    f"Лимит слежки: максимум {PUBG_MAX_WATCHES_PER_USER} игроков на пользователя."
                    if result == "limit"
                    else "Не удалось добавить игрока в слежку."
                )
                embed = self.build_error_embed(error_text)
                attachments = []
                view = BanResultView(menu_view, back_target="watch")
            else:
                menu_view.anticheat_panel_token += 1
                anticheat_token = menu_view.anticheat_panel_token
                embed = self.build_player_detail_embed(item, anticheat_loading=True)
                attachments = self.build_status_attachments(status)
                view = BanPlayerDetailView(menu_view, item)
        else:
            item = None
            anticheat_token = 0
            embed, attachments, view, _status, _looker_stats = await self.build_status_result_view(
                menu_view,
                player,
                platform,
                back_target="watch",
                status=status,
                fetch_stats=False,
            )

        message = await interaction.edit_original_response(embed=embed, attachments=attachments, view=view)
        menu_view.message = message
        if item is not None:
            self.create_background_task(
                self.refresh_quick_watch_anticheat_after_full_stats(interaction, menu_view, item, anticheat_token),
                name=f"pubg-quick-watch-anticheat-refresh-{interaction.user.id}",
            )

    async def refresh_quick_watch_anticheat_after_full_stats(
        self,
        interaction: discord.Interaction,
        menu_view: BanMenuView,
        item: PubgWatchState,
        token: int,
    ) -> None:
        await asyncio.sleep(3)
        if menu_view.anticheat_panel_token != token:
            return

        progress_steps: list[str] = []
        current_step: str | None = None

        async def update_anticheat_progress(step: str) -> None:
            nonlocal current_step
            if current_step:
                progress_steps.append(current_step)
            current_step = step
            if menu_view.anticheat_panel_token != token:
                return

            try:
                message = await interaction.edit_original_response(
                    embed=self.build_player_detail_embed(
                        item,
                        anticheat_loading=True,
                        anticheat_steps=progress_steps,
                        anticheat_current_step=current_step,
                    ),
                    attachments=self.build_status_attachments(item["last_status"]),
                    view=BanPlayerDetailView(menu_view, item),
                )
                menu_view.message = message
            except (discord.Forbidden, discord.HTTPException, discord.NotFound):
                logging.exception("Не удалось обновить прогресс античит-сводки после /pubgwatch для игрока %s", item["player"])

        await update_anticheat_progress("Подготавливаю запрос античит-сводки.")
        looker_stats = await self.safe_fetch_pubg_stats(
            item["player"],
            full=True,
            progress_callback=update_anticheat_progress,
        )
        if menu_view.anticheat_panel_token != token:
            return
        updated_item = await self.update_watch_risk_for_user(
            interaction.user.id,
            item["player"],
            item["platform"],
            looker_stats,
            item["last_status"],
        )
        display_item = updated_item or item

        try:
            message = await interaction.edit_original_response(
                embed=self.build_player_detail_embed(display_item, looker_stats=looker_stats, show_anticheat=True),
                attachments=self.build_status_attachments(display_item["last_status"]),
                view=BanPlayerDetailView(menu_view, display_item),
            )
            menu_view.message = message
        except (discord.Forbidden, discord.HTTPException, discord.NotFound):
            logging.exception("Не удалось обновить античит-сводку после /pubgwatch для игрока %s", item["player"])

    async def run_profile_set(self, interaction: discord.Interaction, player: str) -> None:
        if not await self.ensure_allowed_interaction(interaction):
            return

        validated_player, error = self.validate_player(player)
        if validated_player is None:
            await interaction.response.send_message(embed=self.build_player_name_error_embed(error), ephemeral=True)
            return

        player = validated_player
        platform = "steam"
        await interaction.response.defer(thinking=True, ephemeral=True)
        await interaction.edit_original_response(
            embed=self.build_loading_embed(f"Проверяю профиль `{player}`."),
            attachments=[],
            view=None,
        )
        status = await self.safe_fetch_status(player, platform)
        if self.is_player_not_found(status):
            await interaction.edit_original_response(
                embed=self.build_player_not_found_embed(player, platform),
                attachments=self.build_player_not_found_attachments(),
            )
            return

        if status is None and PUBG_OFFICIAL_API_KEY:
            api_player = await self.fetch_pubg_api_player(player, platform)
            if api_player is None:
                await interaction.edit_original_response(
                    embed=self.build_status_unavailable_embed(player, platform),
                    attachments=[],
                )
                return

        saved_player = await self.set_saved_profile(interaction.user.id, player)
        refresh_task = self.schedule_recent_killers_refresh(saved_player, platform)
        await self.send_log(f"<@{interaction.user.id}> сохранил PUBG профиль: `{saved_player}`.", discord.Color.green())
        await interaction.edit_original_response(
            embed=self.build_profile_saved_embed(
                saved_player,
                status if self.is_trackable_status(status) else None,
                recent_killers_status=(
                    "Список обновляется в фоне."
                    if refresh_task is not None
                    else "Для списка нужен `PUBG_API_KEY`."
                ),
            ),
            attachments=self.build_status_attachments(status),
        )
        if refresh_task is not None:
            self.create_background_task(
                self.refresh_profile_response_after_killers_update(interaction, saved_player, status),
                name=f"pubg-profile-response-refresh-{interaction.user.id}",
            )

    async def refresh_profile_response_after_killers_update(
        self,
        interaction: discord.Interaction,
        player: str,
        status: str | None,
    ) -> None:
        await self.wait_recent_killers_refresh(player)
        cached_killers = self.get_cached_recent_killers_for_panel(player, allow_stale=True)
        recent_status = (
            f"Список обновлён: найдено `{len(cached_killers)}` игроков."
            if cached_killers
            else "Обновление завершено, новых данных по последним матчам нет."
        )
        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            await interaction.edit_original_response(
                embed=self.build_profile_saved_embed(
                    player,
                    status if self.is_trackable_status(status) else None,
                    recent_killers_status=recent_status,
                ),
                attachments=self.build_status_attachments(status),
            )

    async def run_my_profile(self, interaction: discord.Interaction) -> None:
        if not await self.ensure_allowed_interaction(interaction):
            return

        player = await self.get_saved_profile(interaction.user.id)
        await interaction.response.send_message(embed=self.build_my_profile_embed(player), ephemeral=True)

    async def run_profile_clear(self, interaction: discord.Interaction) -> None:
        if not await self.ensure_allowed_interaction(interaction):
            return

        removed = await self.clear_saved_profile(interaction.user.id)
        if removed is None:
            await interaction.response.send_message(embed=self.build_error_embed("У тебя не был сохранён PUBG ник."), ephemeral=True)
            return

        await interaction.response.send_message(embed=self.build_success_embed(f"Удалил сохранённый PUBG ник `{removed}`."), ephemeral=True)

    async def open_main_menu(self, interaction: discord.Interaction) -> None:
        if not await self.ensure_allowed_interaction(interaction):
            return

        await self.delete_previous_menu(interaction.user.id)
        view = BanMenuView(self, interaction.user.id)

        message = await self.send_menu_interaction_response(
            interaction,
            view,
            ephemeral=interaction.guild is not None,
        )

        view.message = message
        self.last_menu_messages[interaction.user.id] = message

    async def notify_expired_watch(self, user_id: str, player: str) -> None:
        try:
            user = await self.bot.fetch_user(int(user_id))
            await user.send(embed=self.build_expired_watch_embed(player))
        except discord.Forbidden:
            logging.warning("Не удалось отправить ЛС пользователю %s об окончании PUBG-слежки", user_id)
        except discord.HTTPException:
            logging.exception("Discord API не смог отправить сообщение об окончании PUBG-слежки пользователю %s", user_id)

    async def remove_expired_watches(self) -> None:
        async with self.lock:
            expired_items: list[tuple[str, str]] = []
            for user_id, items in list(self.watchlist.items()):
                active_items = []
                for item in items:
                    if self.is_expired(item):
                        expired_items.append((user_id, item["player"]))
                    else:
                        active_items.append(item)

                if active_items:
                    self.watchlist[user_id] = active_items
                else:
                    self.watchlist.pop(user_id, None)

            if expired_items:
                self.schedule_save()

        for user_id, player in expired_items:
            await self.notify_expired_watch(user_id, player)

    def start(self) -> None:
        if self.checker_task is not None and not self.checker_task.done():
            return

        self.checker_task = self.create_background_task(self.checker_loop(), name="pubg-ban-checker")

    async def check_single_watch(
        self,
        user_id: str,
        item: PubgWatchState,
        send_notification: bool = True,
        log_result: bool = True,
    ) -> str | None:
        player = item["player"]
        platform = item["platform"]

        try:
            status = await self.fetch_status(player, platform)
        except (aiohttp.ClientError, asyncio.TimeoutError, json.JSONDecodeError):
            logging.exception("Не удалось проверить PUBG-статус игрока %s (%s)", player, platform)
            return None

        if status is None:
            logging.warning("PUBG-статус игрока %s (%s) не найден", player, platform)
            return None

        normalized_status = self.normalize_status(status)
        if log_result:
            await self.send_log(
                f"Статус найден: `{player}` (`{platform}`) -> `{status}`.",
                self.get_status_color(status),
            )
        should_notify = False
        remove_after_notification = False
        async with self.lock:
            current_items = self.watchlist.get(user_id, [])
            current_item = next(
                (
                    current_item
                    for current_item in current_items
                    if current_item["platform"] == platform and current_item["player"].lower() == player.lower()
                ),
                None,
            )
            if current_item is None:
                return None

            notified_statuses = current_item.setdefault("notified_statuses", [])
            if not isinstance(notified_statuses, list):
                notified_statuses = []
                current_item["notified_statuses"] = notified_statuses

            should_notify = normalized_status in PUBG_NOTIFY_STATUSES and normalized_status not in notified_statuses
            remove_after_notification = should_notify and self.get_watch_type(current_item) == "ban_subscription"
            current_item["last_status"] = status
            current_item["last_checked"] = self.utc_now_iso()
            self.schedule_save()

        if not should_notify:
            return status

        if send_notification:
            try:
                user = await self.bot.fetch_user(int(user_id))
                await user.send(
                    embed=self.build_ban_notification_embed(player, status),
                    files=self.build_status_attachments(status),
                )
            except discord.Forbidden:
                logging.warning("Не удалось отправить ЛС пользователю %s: личные сообщения закрыты", user_id)
            except discord.HTTPException:
                logging.exception("Discord API не смог отправить PUBG-уведомление пользователю %s", user_id)
                return status

        async with self.lock:
            current_items = self.watchlist.get(user_id, [])
            current_item = next(
                (
                    current_item
                    for current_item in current_items
                    if current_item["platform"] == platform and current_item["player"].lower() == player.lower()
                ),
                None,
            )
            if current_item is None:
                return status

            if remove_after_notification:
                self.watchlist[user_id] = [
                    watch
                    for watch in current_items
                    if not (watch["platform"] == platform and watch["player"].lower() == player.lower())
                ]
                if not self.watchlist[user_id]:
                    self.watchlist.pop(user_id, None)
                self.schedule_save()
                return status

            notified_statuses = current_item.setdefault("notified_statuses", [])
            if isinstance(notified_statuses, list) and normalized_status not in notified_statuses:
                notified_statuses.append(normalized_status)
            current_item["notified"] = True
            self.schedule_save()
        return status

    async def refresh_user_watches_embed(self, user_id: int) -> discord.Embed:
        watches = await self.get_user_watches(user_id)
        if not watches:
            return self.build_status_embed([])

        semaphore = asyncio.Semaphore(PUBG_CHECK_CONCURRENCY)
        user_key = str(user_id)

        async def refresh_item(item: PubgWatchState) -> str | None:
            async with semaphore:
                return await self.check_single_watch(user_key, item, send_notification=False, log_result=False)

        results = await asyncio.gather(*(refresh_item(item) for item in watches), return_exceptions=True)
        checked_count = sum(1 for result in results if not isinstance(result, Exception))
        for result in results:
            if isinstance(result, Exception):
                logging.exception(
                    "Ручное обновление PUBG-слежки завершилось ошибкой",
                    exc_info=(type(result), result, result.__traceback__),
                )

        await self.send_log(
            f"<@{user_id}> вручную обновил список слежки: проверено {checked_count} записей.",
            discord.Color.blurple(),
        )
        return await self.build_user_status_embed(user_id)

    async def scan_profiles_for_suspicious_killers(self) -> int:
        if not PUBG_OFFICIAL_API_KEY:
            return 0

        async with self.lock:
            profiles = list(self.profiles.items())
        if not profiles:
            return 0

        semaphore = asyncio.Semaphore(PUBG_SUSPICIOUS_SCAN_CONCURRENCY)

        async def scan_profile(user_id: str, profile_player: str) -> int:
            async with semaphore:
                return await self.notify_suspicious_recent_killers_for_user(user_id, profile_player)

        results = await asyncio.gather(
            *(scan_profile(user_id, profile_player) for user_id, profile_player in profiles),
            return_exceptions=True,
        )
        sent_count = 0
        for result in results:
            if isinstance(result, Exception):
                logging.exception(
                    "Проверка подозрительных PUBG-убийц завершилась ошибкой",
                    exc_info=(type(result), result, result.__traceback__),
                )
                continue
            sent_count += result
        return sent_count

    async def checker_loop(self) -> None:
        await self.bot.wait_until_ready()

        while not self.bot.is_closed():
            try:
                await self.remove_expired_watches()

                async with self.lock:
                    items = [
                        (user_id, item.copy())
                        for user_id, user_items in self.watchlist.items()
                        for item in user_items
                    ]

                status_counts: dict[str, int] = {}
                checked_count = 0
                semaphore = asyncio.Semaphore(PUBG_CHECK_CONCURRENCY)

                async def check_item(user_id: str, item: PubgWatchState) -> str | None:
                    async with semaphore:
                        return await self.check_single_watch(user_id, item, log_result=False)

                results = await asyncio.gather(
                    *(check_item(user_id, item) for user_id, item in items),
                    return_exceptions=True,
                )
                for result in results:
                    if isinstance(result, Exception):
                        logging.exception("Плановая PUBG-проверка завершилась ошибкой", exc_info=(type(result), result, result.__traceback__))
                        continue
                    status = result
                    if status is not None:
                        checked_count += 1
                        status_label = self.localize_status(status, status)
                        status_counts[status_label] = status_counts.get(status_label, 0) + 1

                status_summary = ", ".join(
                    f"{label}: {count}"
                    for label, count in sorted(status_counts.items(), key=lambda pair: pair[0])
                ) or "нет успешных ответов"
                await self.send_log(
                    "Плановая проверка завершена:\n"
                    f"успешно {checked_count}/{len(items)} записей;\n"
                    f"{status_summary}.",
                    discord.Color.blurple(),
                )
                suspicious_count = await self.scan_profiles_for_suspicious_killers()
                if suspicious_count:
                    await self.send_log(
                        f"Отправлено уведомлений о подозрительных игроках: {suspicious_count}.",
                        discord.Color.orange(),
                    )
            except Exception:
                logging.exception("Плановая PUBG-проверка завершилась неожиданной ошибкой")
            await asyncio.sleep(PUBG_CHECK_INTERVAL_HOURS * 60 * 60)

    async def close(self) -> None:
        self.is_shutting_down = True

        if self.checker_task is not None and not self.checker_task.done():
            self.checker_task.cancel()
            with suppress(asyncio.CancelledError):
                await self.checker_task

        if self.save_task is not None and not self.save_task.done():
            self.save_task.cancel()
            with suppress(asyncio.CancelledError):
                await self.save_task

        for task in list(self.recent_killers_tasks.values()):
            if not task.done():
                task.cancel()
        for task in list(self.recent_killers_tasks.values()):
            with suppress(asyncio.CancelledError):
                await task
        self.recent_killers_tasks.clear()

        if self.http_session is not None and not self.http_session.closed:
            await self.http_session.close()

        await self.flush()
