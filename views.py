import asyncio
import logging
from contextlib import suppress
from typing import Any

import discord

from constants import (
    PUBG_MAX_WATCHES_PER_USER,
    PUBG_RECENT_KILLER_SUGGESTION_LIMIT,
    PUBG_WATCHER_MENU_IMAGE_PATH,
)
from modals import BanPlayerModal, ProfilePlayerModal
from models import PubgRecentKiller, PubgWatchState


async def reject_foreign_interaction(interaction: discord.Interaction) -> bool:
    message = "Эта панель привязана к другому пользователю. Открой свою через `/pubg`."
    with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
        else:
            await interaction.response.send_message(message, ephemeral=True)
    return False


class PubgBaseView(discord.ui.View):
    async def on_error(
        self,
        interaction: discord.Interaction,
        error: Exception,
        item: discord.ui.Item[Any],
    ) -> None:
        logging.exception("PUBG UI callback failed: item=%s", item, exc_info=(type(error), error, error.__traceback__))
        message = "Действие не выполнилось. Открой `/pubg` и попробуй ещё раз."
        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)


class BanResultView(PubgBaseView):
    def __init__(
        self,
        menu_view: "BanMenuView",
        back_target: str = "main",
        watch_player: str | None = None,
        watch_platform: str | None = None,
        watch_status: str | None = None,
        allow_refresh: bool = False,
        looker_stats: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(timeout=600)
        self.menu_view = menu_view
        self.back_target = back_target
        self.watch_player = watch_player
        self.watch_platform = watch_platform
        self.watch_status = watch_status
        self.allow_refresh = allow_refresh
        self.looker_stats = looker_stats

        if watch_player is not None and watch_platform is not None and watch_status is not None:
            normalized_status = self.menu_view.watcher.normalize_status(watch_status)
            watch_button = discord.ui.Button(
                label="🔔 Сообщить если забанят" if normalized_status == "not banned" else "📌 Сохранить в слежку",
                style=discord.ButtonStyle.success,
            )
            watch_button.callback = self.watch_button_callback
            self.add_item(watch_button)

        if watch_player is not None and watch_platform is not None:
            refresh_player_button = discord.ui.Button(
                label="🔄 Обновить статус",
                style=discord.ButtonStyle.primary,
            )
            refresh_player_button.callback = self.refresh_player_button_callback
            self.add_item(refresh_player_button)

        if allow_refresh:
            refresh_button = discord.ui.Button(
                label="🔄 Обновить список",
                style=discord.ButtonStyle.primary,
            )
            refresh_button.callback = self.refresh_button_callback
            self.add_item(refresh_button)

        if watch_player is not None:
            stats_button = discord.ui.Button(
                label="📊 Статистика",
                style=discord.ButtonStyle.secondary,
            )
            stats_button.callback = self.stats_button_callback
            self.add_item(stats_button)
        else:
            delete_button = discord.ui.Button(
                label="🗑️ Удалить сообщение",
                style=discord.ButtonStyle.danger,
            )
            delete_button.callback = self.delete_button_callback
            self.add_item(delete_button)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.menu_view.owner_id:
            self.menu_view.used = True
            return True

        return await reject_foreign_interaction(interaction)

    @discord.ui.button(label="↩️ Назад", style=discord.ButtonStyle.primary)
    async def back_button(self, interaction: discord.Interaction, _button: discord.ui.Button["BanResultView"]) -> None:
        self.menu_view.message = interaction.message
        self.menu_view.anticheat_panel_token += 1
        if self.back_target == "check":
            await self.menu_view.show_check_panel(interaction)
            return
        if self.back_target == "profile":
            await self.menu_view.edit_to_profile_panel(interaction)
            return
        if self.back_target == "watch_list":
            embed = await self.menu_view.watcher.build_user_status_embed(interaction.user.id)
            watches = await self.menu_view.watcher.get_user_watches(interaction.user.id)
            await interaction.response.edit_message(embed=embed, attachments=[], view=build_watch_list_view(self.menu_view, watches))
            return
        if self.back_target == "watch_detail":
            if self.watch_player is not None and self.watch_platform is not None:
                item = await self.menu_view.watcher.get_user_watch(interaction.user.id, self.watch_player, self.watch_platform)
                if item is not None:
                    await interaction.response.edit_message(
                        embed=self.menu_view.watcher.build_player_detail_embed(item),
                        attachments=self.menu_view.watcher.build_status_attachments(item["last_status"]),
                        view=BanPlayerDetailView(self.menu_view, item),
                    )
                    return
            embed = await self.menu_view.watcher.build_user_status_embed(interaction.user.id)
            watches = await self.menu_view.watcher.get_user_watches(interaction.user.id)
            await interaction.response.edit_message(embed=embed, attachments=[], view=build_watch_list_view(self.menu_view, watches))
            return
        if self.back_target == "watch":
            await self.menu_view.edit_to_watch_menu(interaction)
            return

        await self.menu_view.edit_to_main_menu(interaction)

    async def delete_button_callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            await interaction.message.delete()

    async def stats_button_callback(self, interaction: discord.Interaction) -> None:
        if self.watch_player is None:
            await interaction.response.defer()
            return

        await interaction.response.defer()
        message: discord.Message | None = None
        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            message = await interaction.edit_original_response(
                embed=self.menu_view.watcher.build_loading_embed(f"Загружаю статистику игрока `{self.watch_player}`."),
                attachments=[],
                view=None,
            )
        if message is not None:
            self.menu_view.message = message
        await self.menu_view.show_progressive_stats_result(
            self.watch_player,
            back_target=self.back_target,
            quick_status=self.watch_status,
        )

    async def watch_button_callback(self, interaction: discord.Interaction) -> None:
        if self.watch_player is None or self.watch_platform is None or self.watch_status is None:
            await interaction.response.defer()
            return

        await interaction.response.defer()
        watch_type = "ban_subscription" if self.menu_view.watcher.normalize_status(self.watch_status) == "not banned" else "manual"
        loading_text = (
            f"Оформляю подписку на бан игрока `{self.watch_player}`."
            if watch_type == "ban_subscription"
            else f"Добавляю `{self.watch_player}` в слежку."
        )
        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            await interaction.edit_original_response(
                embed=self.menu_view.watcher.build_loading_embed(loading_text),
                attachments=[],
                view=None,
            )
        risk_score, risk_label, risk_reasons = self.menu_view.watcher.build_watch_risk_from_stats(
            self.looker_stats,
            self.watch_status,
        )
        item, result = await self.menu_view.watcher.add_watch_for_user(
            interaction.user.id,
            self.watch_player,
            self.watch_platform,
            self.watch_status,
            watch_type=watch_type,
            risk_score=risk_score,
            risk_label=risk_label,
            risk_reasons=risk_reasons,
        )
        if item is None:
            error_text = (
                f"Лимит слежки: максимум {PUBG_MAX_WATCHES_PER_USER} игроков на пользователя."
                if result == "limit"
                else "Не удалось добавить игрока в слежку."
            )
            await interaction.edit_original_response(
                embed=self.menu_view.watcher.build_error_embed(error_text),
                attachments=[],
                view=BanResultView(self.menu_view, back_target=self.back_target),
            )
            return

        await interaction.edit_original_response(
            embed=self.menu_view.watcher.build_player_detail_embed(item),
            attachments=self.menu_view.watcher.build_status_attachments(self.watch_status),
            view=BanPlayerDetailView(self.menu_view, item),
        )

    async def refresh_button_callback(self, interaction: discord.Interaction) -> None:
        await interaction.response.defer()
        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            await interaction.edit_original_response(
                embed=self.menu_view.watcher.build_loading_embed("Обновляю список слежки."),
                attachments=[],
                view=None,
            )
        embed = await self.menu_view.watcher.refresh_user_watches_embed(interaction.user.id)
        watches = await self.menu_view.watcher.get_user_watches(interaction.user.id)
        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            message = await interaction.edit_original_response(
                embed=embed,
                attachments=[],
                view=build_watch_list_view(self.menu_view, watches),
            )
            self.menu_view.message = message

    async def refresh_player_button_callback(self, interaction: discord.Interaction) -> None:
        if self.watch_player is None or self.watch_platform is None:
            await interaction.response.defer()
            return

        await interaction.response.defer()
        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            await interaction.edit_original_response(
                embed=self.menu_view.watcher.build_loading_embed(f"Обновляю статус игрока `{self.watch_player}`."),
                attachments=[],
                view=None,
            )
        embed, attachments, view, status, _looker_stats = await self.menu_view.watcher.build_status_result_view(
            self.menu_view,
            self.watch_player,
            self.watch_platform,
            back_target=self.back_target,
            looker_stats=self.looker_stats,
            use_cache=False,
            fetch_stats=False,
        )

        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            message = await interaction.edit_original_response(embed=embed, attachments=attachments, view=view)
            self.menu_view.message = message
        if status is not None and self.menu_view.watcher.is_trackable_status(status):
            self.menu_view.schedule_status_anticheat_refresh(self.watch_player, self.watch_platform, status, self.back_target)


class BanMenuView(PubgBaseView):
    def __init__(self, watcher: "PubgBanWatcher", owner_id: int) -> None:
        super().__init__(timeout=600)
        self.watcher = watcher
        self.owner_id = owner_id
        self.message: discord.Message | None = None
        self.used = False
        self.check_panel_token = 0
        self.stats_panel_token = 0
        self.anticheat_panel_token = 0
        self.profile_panel_token = 0
        self.stats_active_section = "overview"

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.owner_id:
            self.used = True
            return True

        return await reject_foreign_interaction(interaction)

    async def on_timeout(self) -> None:
        if self.used or self.message is None:
            return

        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            await self.message.delete()

    async def show_loading(self, description: str) -> None:
        if self.message is None:
            return

        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            await self.message.edit(
                embed=self.watcher.build_loading_embed(description),
                attachments=[],
                view=None,
            )

    async def show_profile_panel(
        self,
        embed: discord.Embed | None = None,
        attachments: list[discord.File] | None = None,
    ) -> None:
        if self.message is None:
            return

        if embed is None:
            player = await self.watcher.get_saved_profile(self.owner_id)
            embed = self.watcher.build_profile_panel_embed(player)
        if attachments is None:
            attachments = []

        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            await self.message.edit(
                embed=embed,
                attachments=attachments,
                view=ProfilePanelView(self),
            )

    async def refresh_profile_panel_after_killers_update(
        self,
        player: str,
        status: str | None,
        token: int,
    ) -> None:
        await self.watcher.wait_recent_killers_refresh(player)
        if self.profile_panel_token != token or self.message is None:
            return

        cached_killers = self.watcher.get_cached_recent_killers_for_panel(player, allow_stale=True)
        recent_status = (
            f"Список обновлён: найдено `{len(cached_killers)}` игроков."
            if cached_killers
            else "Обновление завершено, новых данных по последним матчам нет."
        )
        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            await self.message.edit(
                embed=self.watcher.build_profile_saved_embed(
                    player,
                    status if self.watcher.is_trackable_status(status) else None,
                    recent_killers_status=recent_status,
                ),
                attachments=self.watcher.build_status_attachments(status),
                view=ProfilePanelView(self),
            )

    async def show_check_panel(
        self,
        interaction: discord.Interaction,
        force_refresh: bool = False,
    ) -> None:
        self.message = interaction.message
        self.check_panel_token += 1
        self.stats_panel_token += 1
        self.anticheat_panel_token += 1
        token = self.check_panel_token
        await interaction.response.defer()

        profile = await self.watcher.get_saved_profile(interaction.user.id)
        killers: list[PubgRecentKiller] = []
        is_refreshing = False
        if profile:
            fresh_killers = self.watcher.get_cached_recent_killers_for_panel(profile)
            if fresh_killers and not force_refresh:
                killers = fresh_killers
            else:
                killers = self.watcher.get_cached_recent_killers_for_panel(profile, allow_stale=True)
                refresh_task = self.watcher.schedule_recent_killers_refresh(profile)
                is_refreshing = force_refresh or refresh_task is not None

        embed = self.watcher.build_check_panel_embed(profile, killers, is_refreshing=is_refreshing)
        message = await interaction.edit_original_response(
            embed=embed,
            attachments=[],
            view=CheckPanelView(self, killers),
        )
        self.message = message
        if profile and is_refreshing:
            self.watcher.create_background_task(
                self.refresh_check_panel_after_killers_update(message, profile, token),
                name=f"pubg-check-panel-refresh-{interaction.user.id}",
            )

    async def refresh_check_panel_after_killers_update(
        self,
        message: discord.Message,
        profile: str,
        token: int,
    ) -> None:
        await self.watcher.wait_recent_killers_refresh(profile)
        if self.check_panel_token != token or self.message is None or self.message.id != message.id:
            return

        killers = self.watcher.get_cached_recent_killers_for_panel(profile, allow_stale=True)
        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            await message.edit(
                embed=self.watcher.build_check_panel_embed(profile, killers, is_refreshing=False),
                attachments=[],
                view=CheckPanelView(self, killers),
            )

    async def edit_to_profile_panel(self, interaction: discord.Interaction) -> None:
        self.check_panel_token += 1
        self.stats_panel_token += 1
        self.anticheat_panel_token += 1
        self.profile_panel_token += 1
        self.message = interaction.message
        player = await self.watcher.get_saved_profile(interaction.user.id)
        await interaction.response.edit_message(
            embed=self.watcher.build_profile_panel_embed(player),
            attachments=[],
            view=ProfilePanelView(self),
        )

    async def run_saved_profile_action(self, interaction: discord.Interaction, action: str) -> None:
        player = await self.watcher.get_saved_profile(interaction.user.id)
        if not player:
            await interaction.response.edit_message(
                embed=self.watcher.build_profile_required_embed(),
                attachments=[],
                view=ProfilePanelView(self),
            )
            return

        platform = "steam"
        await interaction.response.defer()
        if action == "stats":
            message = await interaction.edit_original_response(
                embed=self.watcher.build_loading_embed(f"Загружаю статистику профиля `{player}`."),
                attachments=[],
                view=None,
            )
            self.message = message
            await self.show_progressive_stats_result(player, back_target="profile")
            return

        loading_text = (
            f"Проверяю профиль `{player}` перед добавлением в слежку."
            if action == "watch"
            else f"Проверяю бан-статус профиля `{player}`."
        )
        await interaction.edit_original_response(
            embed=self.watcher.build_loading_embed(loading_text),
            attachments=[],
            view=None,
        )
        status = await self.watcher.safe_fetch_status(player, platform, use_cache=False)
        result_status: str | None = None
        if status is not None and self.watcher.is_trackable_status(status) and action == "watch":
            watch_type = "ban_subscription" if self.watcher.normalize_status(status) == "not banned" else "manual"
            item, result = await self.watcher.add_watch_for_user(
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
                    else "Не удалось добавить профиль в слежку."
                )
                embed = self.watcher.build_error_embed(error_text)
                attachments = []
                view = BanResultView(self, back_target="profile")
            else:
                embed = self.watcher.build_player_detail_embed(item)
                attachments = self.watcher.build_status_attachments(status)
                view = BanPlayerDetailView(self, item)
        else:
            embed, attachments, view, result_status, _looker_stats = await self.watcher.build_status_result_view(
                self,
                player,
                platform,
                back_target="profile",
                status=status,
                fetch_stats=False,
            )

        message = await interaction.edit_original_response(embed=embed, attachments=attachments, view=view)
        self.message = message
        if action != "watch" and result_status is not None and self.watcher.is_trackable_status(result_status):
            self.schedule_status_anticheat_refresh(player, platform, result_status, "profile")

    async def show_result(
        self,
        embed: discord.Embed,
        back_target: str = "main",
        status: str | None = None,
        attachments: list[discord.File] | None = None,
        watch_player: str | None = None,
        watch_platform: str | None = None,
        looker_stats: dict[str, Any] | None = None,
    ) -> None:
        if self.message is None:
            return

        if attachments is None:
            attachments = self.watcher.build_status_attachments(status)
        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            await self.message.edit(
                embed=embed,
                attachments=attachments,
                view=BanResultView(
                    self,
                    back_target=back_target,
                    watch_player=watch_player,
                    watch_platform=watch_platform,
                    watch_status=status,
                    looker_stats=looker_stats,
                ),
            )

    async def show_status_result(
        self,
        player: str,
        platform: str = "steam",
        *,
        back_target: str = "main",
        use_cache: bool = False,
    ) -> None:
        if self.message is None:
            return

        embed, attachments, view, status, _looker_stats = await self.watcher.build_status_result_view(
            self,
            player,
            platform,
            back_target=back_target,
            use_cache=use_cache,
            fetch_stats=False,
        )
        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            await self.message.edit(embed=embed, attachments=attachments, view=view)
        if status is not None and self.watcher.is_trackable_status(status):
            self.schedule_status_anticheat_refresh(player, platform, status, back_target)

    def schedule_status_anticheat_refresh(
        self,
        player: str,
        platform: str,
        status: str,
        back_target: str,
    ) -> None:
        self.anticheat_panel_token += 1
        token = self.anticheat_panel_token
        self.watcher.create_background_task(
            self.refresh_status_anticheat_after_full_stats(player, platform, status, back_target, token),
            name=f"pubg-status-anticheat-refresh-{self.owner_id}",
        )

    async def refresh_status_anticheat_after_full_stats(
        self,
        player: str,
        platform: str,
        status: str,
        back_target: str,
        token: int,
    ) -> None:
        await asyncio.sleep(1.5)
        if self.anticheat_panel_token != token or self.message is None:
            return

        progress_steps: list[str] = []
        current_step: str | None = None

        async def update_anticheat_progress(step: str) -> None:
            nonlocal current_step
            if current_step:
                progress_steps.append(current_step)
            current_step = step
            if self.anticheat_panel_token != token or self.message is None:
                return

            embed = self.watcher.build_ban_embed(
                player,
                platform,
                status,
                anticheat_loading=True,
                anticheat_steps=progress_steps,
                anticheat_current_step=current_step,
            )
            view = BanResultView(
                self,
                back_target=back_target,
                watch_player=player,
                watch_platform=platform,
                watch_status=status,
            )
            with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
                await self.message.edit(embed=embed, attachments=self.watcher.build_status_attachments(status), view=view)

        await update_anticheat_progress("Подготавливаю запрос античит-сводки.")
        looker_stats = await self.watcher.safe_fetch_pubg_stats(
            player,
            full=True,
            progress_callback=update_anticheat_progress,
        )
        if self.anticheat_panel_token != token or self.message is None:
            return

        embed = self.watcher.build_ban_embed(player, platform, status, looker_stats=looker_stats)
        view = BanResultView(
            self,
            back_target=back_target,
            watch_player=player,
            watch_platform=platform,
            watch_status=status,
            looker_stats=looker_stats,
        )
        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            await self.message.edit(embed=embed, attachments=self.watcher.build_status_attachments(status), view=view)

    async def show_stats_result(self, player: str, stats: dict[str, Any]) -> None:
        if self.message is None:
            return

        view = PubgStatsView(self.watcher, self.owner_id, player, stats, menu_view=self, back_target="main")
        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            await self.message.edit(
                embed=self.watcher.build_pubglooker_stats_embed(player, stats),
                attachments=[],
                view=view,
            )

    async def show_stats_unavailable_result(self, player: str, back_target: str = "main") -> None:
        if self.message is None:
            return

        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            await self.message.edit(
                embed=self.watcher.build_pubglooker_unavailable_embed(player),
                attachments=[],
                view=BanResultView(self, back_target=back_target),
            )

    async def show_progressive_stats_result(
        self,
        player: str,
        *,
        back_target: str = "main",
        quick_status: str | None = None,
    ) -> None:
        if self.message is None:
            return

        self.stats_panel_token += 1
        token = self.stats_panel_token
        progress_steps: list[str] = []
        current_step: str | None = None

        async def update_initial_progress(step: str) -> None:
            nonlocal current_step
            if current_step:
                progress_steps.append(current_step)
            current_step = step
            if self.message is None or self.stats_panel_token != token:
                return
            with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
                await self.message.edit(
                    embed=self.watcher.build_stats_progress_embed(player, progress_steps, current_step),
                    attachments=[],
                    view=None,
                )

        await update_initial_progress("Подготавливаю запрос статистики.")
        stats = await self.watcher.safe_fetch_pubg_stats(
            player,
            full=False,
            progress_callback=update_initial_progress,
        )
        if stats is None:
            await self.show_stats_unavailable_result(player, back_target=back_target)
            return

        self.stats_active_section = "overview"
        embed = self.watcher.build_pubglooker_stats_embed(player, stats)
        if not self.watcher.is_full_pubg_stats(stats):
            self.watcher.add_limited_field(
                embed,
                "Детали",
                "Матчи, рейтинг, оружие, карты и тиммейты догружаются в фоне.",
                inline=False,
            )
        view = PubgStatsView(
            self.watcher,
            self.owner_id,
            player,
            stats,
            menu_view=self,
            quick_status=quick_status,
            back_target=back_target,
            active_section=self.stats_active_section,
        )
        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            message = await self.message.edit(embed=embed, attachments=[], view=view)
            self.message = message

        if not self.watcher.is_full_pubg_stats(stats):
            self.watcher.create_background_task(
                self.refresh_stats_panel_after_full_load(player, token, back_target, quick_status, stats),
                name=f"pubg-stats-panel-refresh-{self.owner_id}",
            )

    async def refresh_stats_panel_after_full_load(
        self,
        player: str,
        token: int,
        back_target: str,
        quick_status: str | None,
        initial_stats: dict[str, Any] | None = None,
    ) -> None:
        progress_steps: list[str] = []
        current_step: str | None = None

        async def update_full_progress(step: str) -> None:
            nonlocal current_step
            if current_step:
                progress_steps.append(current_step)
            current_step = step
            if self.stats_panel_token != token or self.message is None:
                return

            display_stats = self.watcher.get_cached_stats(player, "steam", full=False) or initial_stats
            if display_stats is None:
                embed = self.watcher.build_stats_progress_embed(player, progress_steps, current_step)
                view = None
            else:
                view = PubgStatsView(
                    self.watcher,
                    self.owner_id,
                    player,
                    display_stats,
                    menu_view=self,
                    quick_status=quick_status,
                    back_target=back_target,
                    active_section=self.stats_active_section,
                )
                embed = view.build_section_embed(self.stats_active_section)
                self.watcher.add_limited_field(
                    embed,
                    "Догрузка",
                    self.watcher.build_stats_progress_value(progress_steps, current_step),
                    inline=False,
                )

            with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
                message = await self.message.edit(embed=embed, attachments=[], view=view)
                self.message = message

        stats = await self.watcher.safe_fetch_pubg_stats(
            player,
            full=True,
            progress_callback=update_full_progress,
        )
        if self.stats_panel_token != token or self.message is None:
            return
        if stats is None:
            fallback_stats = self.watcher.get_cached_stats(player, "steam", full=False)
            if fallback_stats is not None:
                view = PubgStatsView(
                    self.watcher,
                    self.owner_id,
                    player,
                    fallback_stats,
                    menu_view=self,
                    quick_status=quick_status,
                    back_target=back_target,
                    active_section=self.stats_active_section,
                )
                embed = view.build_section_embed(self.stats_active_section)
                self.watcher.add_limited_field(
                    embed,
                    "Детали",
                    "Не удалось догрузить full-статистику. Попробуй обновить статистику позже.",
                    inline=False,
                )
                with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
                    await self.message.edit(embed=embed, attachments=[], view=view)
            return
        if not self.watcher.is_full_pubg_stats(stats):
            logging.warning("Full PUBG stats for %s returned non-full payload", player)
            return

        view = PubgStatsView(
            self.watcher,
            self.owner_id,
            player,
            stats,
            menu_view=self,
            quick_status=quick_status,
            back_target=back_target,
            active_section=self.stats_active_section,
        )
        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            await self.message.edit(
                embed=view.build_section_embed(self.stats_active_section),
                attachments=[],
                view=view,
            )

    async def edit_to_main_menu(self, interaction: discord.Interaction) -> None:
        self.check_panel_token += 1
        self.stats_panel_token += 1
        self.anticheat_panel_token += 1
        self.profile_panel_token += 1
        embed = await self.watcher.build_control_panel_embed(interaction.user.id)
        await interaction.response.edit_message(embed=embed, attachments=self.watcher.build_menu_attachments(), view=self)

    async def edit_to_watch_menu(self, interaction: discord.Interaction) -> None:
        self.check_panel_token += 1
        self.stats_panel_token += 1
        self.anticheat_panel_token += 1
        self.profile_panel_token += 1
        view = BanWatchMenuView(self)
        if PUBG_WATCHER_MENU_IMAGE_PATH.exists():
            file = discord.File(PUBG_WATCHER_MENU_IMAGE_PATH, filename="watcher-menu.png")
            await interaction.response.edit_message(
                embed=self.watcher.build_watcher_menu_image_embed(),
                attachments=[file],
                view=view,
            )
            return

        await interaction.response.edit_message(embed=self.watcher.build_watch_menu_embed(), attachments=[], view=view)

    @discord.ui.button(label="🔎 Проверить", style=discord.ButtonStyle.primary, row=0)
    async def check_player_button(self, interaction: discord.Interaction, _button: discord.ui.Button["BanMenuView"]) -> None:
        await self.show_check_panel(interaction)

    @discord.ui.button(label="📊 Статистика", style=discord.ButtonStyle.secondary, row=0)
    async def stats_button(self, interaction: discord.Interaction, _button: discord.ui.Button["BanMenuView"]) -> None:
        await interaction.response.send_modal(BanPlayerModal(self.watcher, self, "stats"))

    @discord.ui.button(label="📌 Отслеживание", style=discord.ButtonStyle.success, row=0)
    async def watch_menu_button(self, interaction: discord.Interaction, _button: discord.ui.Button["BanMenuView"]) -> None:
        await self.edit_to_watch_menu(interaction)

    @discord.ui.button(label="👤 Профиль", style=discord.ButtonStyle.secondary, row=0)
    async def profile_button(self, interaction: discord.Interaction, _button: discord.ui.Button["BanMenuView"]) -> None:
        await self.edit_to_profile_panel(interaction)

class ProfilePanelView(PubgBaseView):
    def __init__(self, menu_view: BanMenuView) -> None:
        super().__init__(timeout=600)
        self.menu_view = menu_view

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.menu_view.owner_id:
            self.menu_view.used = True
            return True

        return await reject_foreign_interaction(interaction)

    @discord.ui.button(label="💾 Изменить ник", style=discord.ButtonStyle.primary, row=0)
    async def set_profile_button(self, interaction: discord.Interaction, _button: discord.ui.Button["ProfilePanelView"]) -> None:
        await interaction.response.send_modal(ProfilePlayerModal(self.menu_view.watcher, self.menu_view))

    @discord.ui.button(label="✅ Проверить мой бан-статус", style=discord.ButtonStyle.secondary, row=0)
    async def check_profile_button(self, interaction: discord.Interaction, _button: discord.ui.Button["ProfilePanelView"]) -> None:
        await self.menu_view.run_saved_profile_action(interaction, "check")

    @discord.ui.button(label="📈 Моя статистика", style=discord.ButtonStyle.secondary, row=0)
    async def stats_profile_button(self, interaction: discord.Interaction, _button: discord.ui.Button["ProfilePanelView"]) -> None:
        await self.menu_view.run_saved_profile_action(interaction, "stats")

    @discord.ui.button(label="📍 Отслеживать меня", style=discord.ButtonStyle.success, row=1)
    async def watch_profile_button(self, interaction: discord.Interaction, _button: discord.ui.Button["ProfilePanelView"]) -> None:
        await self.menu_view.run_saved_profile_action(interaction, "watch")

    @discord.ui.button(label="🗑️ Удалить ник", style=discord.ButtonStyle.danger, row=1)
    async def clear_profile_button(self, interaction: discord.Interaction, _button: discord.ui.Button["ProfilePanelView"]) -> None:
        removed = await self.menu_view.watcher.clear_saved_profile(interaction.user.id)
        embed = (
            self.menu_view.watcher.build_error_embed("Сохранённый ник ещё не задан.")
            if removed is None
            else self.menu_view.watcher.build_success_embed(f"Удалил сохранённый ник `{removed}`.")
        )
        await interaction.response.edit_message(embed=embed, attachments=[], view=ProfilePanelView(self.menu_view))

    @discord.ui.button(label="🏠 Главное меню", style=discord.ButtonStyle.primary, row=1)
    async def back_button(self, interaction: discord.Interaction, _button: discord.ui.Button["ProfilePanelView"]) -> None:
        await self.menu_view.edit_to_main_menu(interaction)


class CheckPanelView(PubgBaseView):
    def __init__(self, menu_view: BanMenuView, killers: list[PubgRecentKiller]) -> None:
        super().__init__(timeout=600)
        self.menu_view = menu_view
        self.killers = killers[:PUBG_RECENT_KILLER_SUGGESTION_LIMIT]
        options = [
            discord.SelectOption(
                label=killer["name"][:100],
                description=self.menu_view.watcher.format_recent_killer_choice_name(killer)[:100],
                value=str(index),
            )
            for index, killer in enumerate(self.killers)
        ]
        if options:
            self.select_killer.options = options
        else:
            self.remove_item(self.select_killer)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.menu_view.owner_id:
            self.menu_view.used = True
            return True

        return await reject_foreign_interaction(interaction)

    @discord.ui.select(placeholder="Проверить игрока из списка", min_values=1, max_values=1, options=[], row=0)
    async def select_killer(self, interaction: discord.Interaction, select: discord.ui.Select["CheckPanelView"]) -> None:
        self.menu_view.check_panel_token += 1
        selected_index = int(select.values[0])
        selected_killer = self.killers[selected_index]
        player = selected_killer["name"]
        platform = "steam"

        await interaction.response.defer()
        await interaction.edit_original_response(
            embed=self.menu_view.watcher.build_loading_embed(f"Проверяю бан-статус игрока `{player}`."),
            attachments=[],
            view=None,
        )
        embed, attachments, view, _status, _looker_stats = await self.menu_view.watcher.build_status_result_view(
            self.menu_view,
            player,
            platform,
            back_target="check",
            use_cache=False,
            fetch_stats=False,
        )

        message = await interaction.edit_original_response(embed=embed, attachments=attachments, view=view)
        self.menu_view.message = message
        if _status is not None and self.menu_view.watcher.is_trackable_status(_status):
            self.menu_view.schedule_status_anticheat_refresh(player, platform, _status, "check")

    @discord.ui.button(label="🔎 Проверить игрока", style=discord.ButtonStyle.primary, row=1)
    async def manual_check_button(self, interaction: discord.Interaction, _button: discord.ui.Button["CheckPanelView"]) -> None:
        self.menu_view.check_panel_token += 1
        await interaction.response.send_modal(BanPlayerModal(self.menu_view.watcher, self.menu_view, "check"))

    @discord.ui.button(label="🔄 Обновить список", style=discord.ButtonStyle.secondary, row=1)
    async def refresh_button(self, interaction: discord.Interaction, _button: discord.ui.Button["CheckPanelView"]) -> None:
        await self.menu_view.show_check_panel(interaction, force_refresh=True)

    @discord.ui.button(label="🏠 Главное меню", style=discord.ButtonStyle.primary, row=1)
    async def back_button(self, interaction: discord.Interaction, _button: discord.ui.Button["CheckPanelView"]) -> None:
        await self.menu_view.edit_to_main_menu(interaction)


class BanWatchMenuView(PubgBaseView):
    def __init__(self, menu_view: BanMenuView) -> None:
        super().__init__(timeout=600)
        self.menu_view = menu_view

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.menu_view.owner_id:
            self.menu_view.used = True
            return True

        return await reject_foreign_interaction(interaction)

    @discord.ui.button(label="➕ Добавить", style=discord.ButtonStyle.success)
    async def watch_player_button(self, interaction: discord.Interaction, _button: discord.ui.Button["BanWatchMenuView"]) -> None:
        await interaction.response.send_modal(BanPlayerModal(self.menu_view.watcher, self.menu_view, "watch"))

    @discord.ui.button(label="📋 Список", style=discord.ButtonStyle.secondary)
    async def status_button(self, interaction: discord.Interaction, _button: discord.ui.Button["BanWatchMenuView"]) -> None:
        await interaction.response.defer()
        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            await interaction.edit_original_response(
                embed=self.menu_view.watcher.build_loading_embed("Открываю список слежки."),
                attachments=[],
                view=None,
            )
        embed = await self.menu_view.watcher.build_user_status_embed(interaction.user.id)
        watches = await self.menu_view.watcher.get_user_watches(interaction.user.id)
        await interaction.edit_original_response(
            embed=embed,
            attachments=[],
            view=build_watch_list_view(self.menu_view, watches),
        )

    @discord.ui.button(label="🧠 Следить за подозрительными", style=discord.ButtonStyle.primary)
    async def smart_watch_button(self, interaction: discord.Interaction, _button: discord.ui.Button["BanWatchMenuView"]) -> None:
        profile = await self.menu_view.watcher.get_saved_profile(interaction.user.id)
        if not profile:
            await interaction.response.edit_message(
                embed=self.menu_view.watcher.build_profile_required_embed(),
                attachments=[],
                view=BanResultView(self.menu_view, back_target="watch"),
            )
            return

        await interaction.response.defer()
        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            await interaction.edit_original_response(
                embed=self.menu_view.watcher.build_loading_embed(
                    f"Ищу подозрительных игроков среди последних убийц профиля `{profile}`."
                ),
                attachments=[],
                view=None,
            )
        result = await self.menu_view.watcher.smart_watch_suspicious_for_user(interaction.user.id, profile)
        watches = await self.menu_view.watcher.get_user_watches(interaction.user.id)
        await interaction.edit_original_response(
            embed=self.menu_view.watcher.build_smart_watch_result_embed(result),
            attachments=[],
            view=build_watch_list_view(self.menu_view, watches) if watches else BanResultView(self.menu_view, back_target="watch"),
        )

    @discord.ui.button(label="➖ Убрать", style=discord.ButtonStyle.danger)
    async def unwatch_button(self, interaction: discord.Interaction, _button: discord.ui.Button["BanWatchMenuView"]) -> None:
        watches = await self.menu_view.watcher.get_user_watches(interaction.user.id)
        if not watches:
            await interaction.response.edit_message(
                embed=self.menu_view.watcher.build_status_embed([]),
                attachments=[],
                view=BanWatchEmptyView(self.menu_view),
            )
            return

        await interaction.response.edit_message(
            embed=self.menu_view.watcher.build_unwatch_select_embed(),
            attachments=[],
            view=BanUnwatchSelectView(self.menu_view, watches),
        )

    @discord.ui.button(label="🏠 Главное меню", style=discord.ButtonStyle.primary)
    async def back_button(self, interaction: discord.Interaction, _button: discord.ui.Button["BanWatchMenuView"]) -> None:
        await self.menu_view.edit_to_main_menu(interaction)


class BanUnwatchSelectView(PubgBaseView):
    def __init__(self, menu_view: BanMenuView, watches: list[PubgWatchState]) -> None:
        super().__init__(timeout=600)
        self.menu_view = menu_view
        self.watches = watches[:PUBG_MAX_WATCHES_PER_USER]
        options = [
            discord.SelectOption(
                label=item["player"][:100],
                description=self.menu_view.watcher.localize_status(item["last_status"])[:100],
                value=str(index),
            )
            for index, item in enumerate(self.watches)
        ]
        self.select_player.options = options

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.menu_view.owner_id:
            self.menu_view.used = True
            return True

        return await reject_foreign_interaction(interaction)

    @discord.ui.select(placeholder="Выбери игрока для удаления", min_values=1, max_values=1, options=[])
    async def select_player(self, interaction: discord.Interaction, select: discord.ui.Select["BanUnwatchSelectView"]) -> None:
        selected_index = int(select.values[0])
        selected_item = self.watches[selected_index]
        platform = selected_item["platform"]
        player = selected_item["player"]
        removed = await self.menu_view.watcher.remove_watch_for_user(interaction.user.id, player=player, platform=platform)
        if removed is None:
            embed = self.menu_view.watcher.build_error_embed("Эта слежка уже не найдена.")
        else:
            embed = self.menu_view.watcher.build_watch_removed_embed(removed["player"])

        await interaction.response.edit_message(embed=embed, attachments=[], view=BanResultView(self.menu_view, back_target="watch"))

    @discord.ui.button(label="↩️ Назад", style=discord.ButtonStyle.primary)
    async def back_button(self, interaction: discord.Interaction, _button: discord.ui.Button["BanUnwatchSelectView"]) -> None:
        await self.menu_view.edit_to_watch_menu(interaction)


class BanWatchEmptyView(PubgBaseView):
    def __init__(self, menu_view: BanMenuView) -> None:
        super().__init__(timeout=600)
        self.menu_view = menu_view

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.menu_view.owner_id:
            self.menu_view.used = True
            return True

        return await reject_foreign_interaction(interaction)

    @discord.ui.button(label="➕ Добавить игрока", style=discord.ButtonStyle.success, row=0)
    async def add_player_button(self, interaction: discord.Interaction, _button: discord.ui.Button["BanWatchEmptyView"]) -> None:
        await interaction.response.send_modal(BanPlayerModal(self.menu_view.watcher, self.menu_view, "watch"))

    @discord.ui.button(label="🏠 Главное меню", style=discord.ButtonStyle.secondary, row=0)
    async def main_menu_button(self, interaction: discord.Interaction, _button: discord.ui.Button["BanWatchEmptyView"]) -> None:
        await self.menu_view.edit_to_main_menu(interaction)


def build_watch_list_view(menu_view: BanMenuView, watches: list[PubgWatchState]) -> discord.ui.View:
    if not watches:
        return BanWatchEmptyView(menu_view)

    return BanWatchListView(menu_view, watches)


class BanWatchListView(PubgBaseView):
    def __init__(self, menu_view: BanMenuView, watches: list[PubgWatchState]) -> None:
        super().__init__(timeout=600)
        self.menu_view = menu_view
        self.watches = watches[:PUBG_MAX_WATCHES_PER_USER]
        options = [
            discord.SelectOption(
                label=item["player"][:100],
                description=self.menu_view.watcher.localize_status(item["last_status"])[:100],
                value=str(index),
            )
            for index, item in enumerate(self.watches)
        ]
        if options:
            self.select_player.options = options
        else:
            self.remove_item(self.select_player)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.menu_view.owner_id:
            self.menu_view.used = True
            return True

        return await reject_foreign_interaction(interaction)

    @discord.ui.select(placeholder="Открыть карточку игрока", min_values=1, max_values=1, options=[])
    async def select_player(self, interaction: discord.Interaction, select: discord.ui.Select["BanWatchListView"]) -> None:
        selected_index = int(select.values[0])
        selected_item = self.watches[selected_index]
        item = await self.menu_view.watcher.get_user_watch(
            interaction.user.id,
            selected_item["player"],
            selected_item["platform"],
        )
        if item is None:
            await interaction.response.edit_message(
                embed=self.menu_view.watcher.build_error_embed("Эта слежка уже не найдена."),
                attachments=[],
                view=BanResultView(self.menu_view, back_target="watch_list"),
            )
            return

        cached_stats = self.menu_view.watcher.get_cached_stats(item["player"], item["platform"], full=True)
        if cached_stats is not None:
            item = (
                await self.menu_view.watcher.update_watch_risk_for_user(
                    interaction.user.id,
                    item["player"],
                    item["platform"],
                    cached_stats,
                    item["last_status"],
                )
                or item
            )
        await interaction.response.edit_message(
            embed=self.menu_view.watcher.build_player_detail_embed(item, looker_stats=cached_stats),
            attachments=self.menu_view.watcher.build_status_attachments(item["last_status"]),
            view=BanPlayerDetailView(self.menu_view, item),
        )

    @discord.ui.button(label="🔄 Обновить список", style=discord.ButtonStyle.primary)
    async def refresh_button(self, interaction: discord.Interaction, _button: discord.ui.Button["BanWatchListView"]) -> None:
        await interaction.response.defer()
        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            await interaction.edit_original_response(
                embed=self.menu_view.watcher.build_loading_embed("Обновляю список слежки."),
                attachments=[],
                view=None,
            )
        embed = await self.menu_view.watcher.refresh_user_watches_embed(interaction.user.id)
        watches = await self.menu_view.watcher.get_user_watches(interaction.user.id)
        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            message = await interaction.edit_original_response(
                embed=embed,
                attachments=[],
                view=build_watch_list_view(self.menu_view, watches),
            )
            self.menu_view.message = message

    @discord.ui.button(label="↩️ Назад", style=discord.ButtonStyle.secondary)
    async def back_button(self, interaction: discord.Interaction, _button: discord.ui.Button["BanWatchListView"]) -> None:
        await self.menu_view.edit_to_watch_menu(interaction)


class BanPlayerDetailView(PubgBaseView):
    def __init__(self, menu_view: BanMenuView, item: PubgWatchState) -> None:
        super().__init__(timeout=600)
        self.menu_view = menu_view
        self.item = item

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.menu_view.owner_id:
            self.menu_view.used = True
            return True

        return await reject_foreign_interaction(interaction)

    @discord.ui.button(label="📊 Статистика", style=discord.ButtonStyle.secondary)
    async def stats_button(self, interaction: discord.Interaction, _button: discord.ui.Button["BanPlayerDetailView"]) -> None:
        await interaction.response.defer()
        message: discord.Message | None = None
        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            message = await interaction.edit_original_response(
                embed=self.menu_view.watcher.build_loading_embed(f"Загружаю статистику игрока `{self.item['player']}`."),
                attachments=[],
                view=None,
            )
        if message is not None:
            self.menu_view.message = message
        await self.menu_view.show_progressive_stats_result(
            self.item["player"],
            back_target="watch_detail",
            quick_status=self.item["last_status"],
        )

    @discord.ui.button(label="🗑️ Удалить", style=discord.ButtonStyle.danger)
    async def delete_button(self, interaction: discord.Interaction, _button: discord.ui.Button["BanPlayerDetailView"]) -> None:
        removed = await self.menu_view.watcher.remove_watch_for_user(
            interaction.user.id,
            player=self.item["player"],
            platform=self.item["platform"],
        )
        embed = (
            self.menu_view.watcher.build_error_embed("Эта слежка уже не найдена.")
            if removed is None
            else self.menu_view.watcher.build_watch_removed_embed(removed["player"])
        )
        await interaction.response.edit_message(embed=embed, attachments=[], view=BanResultView(self.menu_view, back_target="watch_list"))

    @discord.ui.button(label="🔎 Проверить", style=discord.ButtonStyle.primary)
    async def refresh_button(self, interaction: discord.Interaction, _button: discord.ui.Button["BanPlayerDetailView"]) -> None:
        await interaction.response.defer()
        item, result = await self.menu_view.watcher.refresh_watch_for_user(
            interaction.user.id,
            self.item["player"],
            self.item["platform"],
        )
        if item is None:
            embed = self.menu_view.watcher.build_error_embed("Эта слежка уже не найдена." if result == "missing" else "Не удалось обновить статус.")
            attachments: list[discord.File] = []
            view: discord.ui.View = BanResultView(self.menu_view, back_target="watch_list")
        else:
            self.item = item
            self.menu_view.anticheat_panel_token += 1
            token = self.menu_view.anticheat_panel_token
            embed = self.menu_view.watcher.build_player_detail_embed(item, anticheat_loading=True)
            attachments = self.menu_view.watcher.build_status_attachments(item["last_status"])
            view = BanPlayerDetailView(self.menu_view, item)

        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            message = await interaction.edit_original_response(embed=embed, attachments=attachments, view=view)
            self.menu_view.message = message
        if item is not None:
            self.menu_view.watcher.create_background_task(
                self.refresh_anticheat_after_full_stats(interaction, item, token),
                name=f"pubg-watch-anticheat-refresh-{interaction.user.id}",
            )

    async def refresh_anticheat_after_full_stats(
        self,
        interaction: discord.Interaction,
        item: PubgWatchState,
        token: int,
    ) -> None:
        await asyncio.sleep(3)
        if self.menu_view.anticheat_panel_token != token:
            return

        progress_steps: list[str] = []
        current_step: str | None = None

        async def update_anticheat_progress(step: str) -> None:
            nonlocal current_step
            if current_step:
                progress_steps.append(current_step)
            current_step = step
            if self.menu_view.anticheat_panel_token != token:
                return

            try:
                message = await interaction.edit_original_response(
                    embed=self.menu_view.watcher.build_player_detail_embed(
                        item,
                        anticheat_loading=True,
                        anticheat_steps=progress_steps,
                        anticheat_current_step=current_step,
                    ),
                    attachments=self.menu_view.watcher.build_status_attachments(item["last_status"]),
                    view=BanPlayerDetailView(self.menu_view, item),
                )
                self.menu_view.message = message
            except (discord.Forbidden, discord.HTTPException, discord.NotFound):
                logging.exception("Не удалось обновить прогресс античит-сводки для игрока %s", item["player"])

        await update_anticheat_progress("Подготавливаю запрос античит-сводки.")
        looker_stats = await self.menu_view.watcher.safe_fetch_pubg_stats(
            item["player"],
            full=True,
            progress_callback=update_anticheat_progress,
        )
        if self.menu_view.anticheat_panel_token != token:
            return
        updated_item = await self.menu_view.watcher.update_watch_risk_for_user(
            interaction.user.id,
            item["player"],
            item["platform"],
            looker_stats,
            item["last_status"],
        )
        display_item = updated_item or item

        try:
            message = await interaction.edit_original_response(
                embed=self.menu_view.watcher.build_player_detail_embed(display_item, looker_stats=looker_stats, show_anticheat=True),
                attachments=self.menu_view.watcher.build_status_attachments(display_item["last_status"]),
                view=BanPlayerDetailView(self.menu_view, display_item),
            )
            self.menu_view.message = message
        except (discord.Forbidden, discord.HTTPException, discord.NotFound):
            logging.exception("Не удалось обновить античит-сводку для игрока %s", item["player"])

    @discord.ui.button(label="↩️ К списку", style=discord.ButtonStyle.secondary)
    async def back_button(self, interaction: discord.Interaction, _button: discord.ui.Button["BanPlayerDetailView"]) -> None:
        self.menu_view.anticheat_panel_token += 1
        embed = await self.menu_view.watcher.build_user_status_embed(interaction.user.id)
        watches = await self.menu_view.watcher.get_user_watches(interaction.user.id)
        await interaction.response.edit_message(embed=embed, attachments=[], view=build_watch_list_view(self.menu_view, watches))


class PubgStatsView(PubgBaseView):
    def __init__(
        self,
        watcher: "PubgBanWatcher",
        owner_id: int,
        player: str,
        stats: dict[str, Any],
        menu_view: BanMenuView | None = None,
        quick_status: str | None = None,
        back_target: str = "main",
        active_section: str = "overview",
    ) -> None:
        super().__init__(timeout=600)
        self.watcher = watcher
        self.owner_id = owner_id
        self.player = player
        self.stats = stats
        self.menu_view = menu_view
        self.quick_status = quick_status
        self.back_target = back_target
        self.active_section = active_section

        profile_url = self.watcher.get_pubglooker_profile_link(self.stats, self.player)
        self.add_item(
            discord.ui.Button(
                label="Открыть профиль",
                style=discord.ButtonStyle.link,
                url=profile_url,
                row=1,
            )
        )

        if menu_view is not None:
            back_button = discord.ui.Button(
                label="↩️ Назад",
                style=discord.ButtonStyle.primary,
                row=1,
            )
            back_button.callback = self.back_button_callback
            self.add_item(back_button)

        self.set_active_section(self.active_section)

    async def interaction_check(self, interaction: discord.Interaction) -> bool:
        if interaction.user.id == self.owner_id:
            if self.menu_view is not None:
                self.menu_view.used = True
            return True

        return await reject_foreign_interaction(interaction)

    def set_active_section(self, section: str) -> None:
        self.active_section = section
        for item in self.children:
            if isinstance(item, discord.ui.Select) and item.custom_id == "pubg_stats_section":
                for option in item.options:
                    option.default = option.value == section

    def build_section_embed(self, section: str) -> discord.Embed:
        if section != "overview" and not self.watcher.is_full_pubg_stats(self.stats):
            labels = {
                "ranked": "Рейтинг",
                "matches": "Матчи",
                "teammates": "Тиммейты",
                "weapons": "Оружие",
                "maps": "Карты",
            }
            embed = self.watcher.build_pubglooker_base_embed(self.player, self.stats, labels.get(section, "Статистика"))
            self.watcher.add_limited_field(
                embed,
                "Детали",
                "Этот раздел догружается в фоне. Карточка обновится автоматически.",
                inline=False,
            )
            return self.watcher.finish_pubglooker_embed(embed)
        if section == "ranked":
            return self.watcher.build_pubglooker_ranked_embed(self.player, self.stats)
        if section == "matches":
            return self.watcher.build_pubglooker_matches_embed(self.player, self.stats)
        if section == "teammates":
            return self.watcher.build_pubglooker_teammates_embed(self.player, self.stats)
        if section == "weapons":
            return self.watcher.build_pubglooker_weapons_embed(self.player, self.stats)
        if section == "maps":
            return self.watcher.build_pubglooker_maps_embed(self.player, self.stats)
        return self.watcher.build_pubglooker_stats_embed(self.player, self.stats)

    async def show_section(self, interaction: discord.Interaction, section: str) -> None:
        self.set_active_section(section)
        if self.menu_view is not None:
            self.menu_view.stats_active_section = section
        try:
            embed = self.build_section_embed(section)
        except Exception:
            logging.exception("Не удалось построить раздел PUBG-статистики %s для игрока %s", section, self.player)
            embed = self.watcher.build_error_embed("Не удалось открыть этот раздел статистики.")

        await interaction.response.defer()
        try:
            message = await interaction.edit_original_response(embed=embed, attachments=[], view=self)
            if self.menu_view is not None:
                self.menu_view.message = message
        except (discord.Forbidden, discord.HTTPException, discord.NotFound):
            logging.exception("Не удалось открыть раздел PUBG-статистики %s для игрока %s", section, self.player)

    @discord.ui.select(
        custom_id="pubg_stats_section",
        placeholder="Раздел статистики",
        min_values=1,
        max_values=1,
        row=0,
        options=[
            discord.SelectOption(label="Обзор", value="overview", description="Главные показатели и сигналы", default=True),
            discord.SelectOption(label="Рейтинг", value="ranked", description="Текущий ранг и история сезонов"),
            discord.SelectOption(label="Матчи", value="matches", description="Последние матчи"),
            discord.SelectOption(label="Тиммейты", value="teammates", description="Частые напарники"),
            discord.SelectOption(label="Оружие", value="weapons", description="Лучшее оружие"),
            discord.SelectOption(label="Карты", value="maps", description="Результаты по картам"),
        ],
    )
    async def section_select(self, interaction: discord.Interaction, select: discord.ui.Select["PubgStatsView"]) -> None:
        await self.show_section(interaction, select.values[0])

    async def back_button_callback(self, interaction: discord.Interaction) -> None:
        if self.menu_view is None:
            await interaction.response.defer()
            return

        self.menu_view.stats_panel_token += 1
        if self.quick_status is None:
            if self.back_target == "profile":
                await self.menu_view.edit_to_profile_panel(interaction)
                return
            if self.back_target == "watch_list":
                embed = await self.watcher.build_user_status_embed(interaction.user.id)
                watches = await self.watcher.get_user_watches(interaction.user.id)
                await interaction.response.edit_message(embed=embed, attachments=[], view=build_watch_list_view(self.menu_view, watches))
                return
            await self.menu_view.edit_to_main_menu(interaction)
            return

        if self.back_target == "watch_detail":
            item = await self.watcher.get_user_watch(interaction.user.id, self.player, "steam")
            if item is not None:
                await interaction.response.edit_message(
                    embed=self.watcher.build_player_detail_embed(item, looker_stats=self.stats, show_anticheat=True),
                    attachments=self.watcher.build_status_attachments(item["last_status"]),
                    view=BanPlayerDetailView(self.menu_view, item),
                )
                return

            embed = await self.watcher.build_user_status_embed(interaction.user.id)
            watches = await self.watcher.get_user_watches(interaction.user.id)
            await interaction.response.edit_message(embed=embed, attachments=[], view=build_watch_list_view(self.menu_view, watches))
            return

        embed = self.watcher.build_ban_embed(
            self.player,
            "steam",
            self.quick_status,
            looker_stats=self.stats,
        )
        await interaction.response.edit_message(
            embed=embed,
            attachments=self.watcher.build_status_attachments(self.quick_status),
            view=BanResultView(
                self.menu_view,
                back_target=self.back_target,
                watch_player=self.player,
                watch_platform="steam",
                watch_status=self.quick_status,
                looker_stats=self.stats,
            ),
        )
