import logging
from contextlib import suppress

import discord

from constants import PUBG_MAX_WATCHES_PER_USER, PUBG_OFFICIAL_API_KEY
from player_names import PLAYER_NAME_HELP, validate_player_name


class PubgBaseModal(discord.ui.Modal):
    async def on_error(self, interaction: discord.Interaction, error: Exception) -> None:
        logging.exception("PUBG modal submit failed", exc_info=(type(error), error, error.__traceback__))
        message = "Форма не отправилась. Открой `/pubg` и попробуй ещё раз."
        with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
            if interaction.response.is_done():
                await interaction.followup.send(message, ephemeral=True)
            else:
                await interaction.response.send_message(message, ephemeral=True)


class BanPlayerModal(PubgBaseModal):
    def __init__(self, watcher: "PubgBanWatcher", menu_view: "BanMenuView", action: str) -> None:
        titles = {
            "check": "Проверить игрока",
            "watch": "Следить за игроком",
            "stats": "Статистика игрока",
        }
        title = titles.get(action, "PUBG Center")
        super().__init__(title=title)
        self.watcher = watcher
        self.menu_view = menu_view
        self.action = action
        self.player_input = discord.ui.TextInput(
            label="Ник игрока",
            placeholder="DiKangPW-122",
            max_length=64,
        )
        self.add_item(self.player_input)

    async def edit_parent_message(
        self,
        interaction: discord.Interaction,
        embed: discord.Embed,
        attachments: list[discord.File] | None = None,
        view: discord.ui.View | None = None,
    ) -> None:
        attachments = attachments or []
        try:
            if not interaction.response.is_done():
                await interaction.response.edit_message(embed=embed, attachments=attachments, view=view)
            else:
                await interaction.edit_original_response(embed=embed, attachments=attachments, view=view)
            with suppress(discord.Forbidden, discord.HTTPException, discord.NotFound):
                self.menu_view.message = await interaction.original_response()
        except (discord.Forbidden, discord.HTTPException, discord.NotFound):
            logging.exception("Не удалось обновить сообщение PUBG Center после modal submit")

    async def on_submit(self, interaction: discord.Interaction) -> None:
        player_validation = validate_player_name(self.player_input.value)
        platform = "steam"

        if not player_validation.is_valid:
            await self.edit_parent_message(
                interaction,
                self.watcher.build_error_embed(player_validation.error or "Укажи ник игрока.", PLAYER_NAME_HELP),
                view=self.build_result_view(),
            )
            return

        player = player_validation.value or ""
        if self.action == "stats":
            await self.edit_parent_message(
                interaction,
                self.watcher.build_loading_embed(f"Загружаю статистику игрока `{player}`."),
            )
            await self.menu_view.show_progressive_stats_result(player)
            return

        loading_text = (
            f"Проверяю игрока `{player}` перед добавлением в слежку."
            if self.action == "watch"
            else f"Проверяю бан-статус игрока `{player}`."
        )
        await self.edit_parent_message(interaction, self.watcher.build_loading_embed(loading_text))
        if self.action == "watch":
            status = await self.watcher.safe_fetch_status(player, platform, use_cache=False)
            if status is None or not self.watcher.is_trackable_status(status):
                await self.menu_view.show_status_result(player, platform, back_target="watch", use_cache=True)
                return

            watch_type = "ban_subscription" if self.watcher.normalize_status(status) == "not banned" else "manual"
            _item, result = await self.watcher.add_watch_for_user(
                interaction.user.id,
                player,
                platform,
                status,
                watch_type=watch_type,
            )
            if result == "limit" or _item is None:
                error_text = (
                    f"Лимит слежки: максимум {PUBG_MAX_WATCHES_PER_USER} игроков на пользователя."
                    if result == "limit"
                    else "Не удалось добавить игрока в слежку."
                )
                await self.menu_view.show_result(self.watcher.build_error_embed(error_text), back_target="watch")
                return

            await self.menu_view.show_result(
                self.watcher.build_watch_added_embed(player, platform, status, updated=result == "updated", watch_type=watch_type),
                back_target="watch",
                status=status,
            )
            return

        await self.menu_view.show_status_result(player, platform, back_target="check", use_cache=False)


    def build_result_view(self) -> discord.ui.View:
        from views import BanResultView

        return BanResultView(self.menu_view)


class ProfilePlayerModal(PubgBaseModal):
    def __init__(self, watcher: "PubgBanWatcher", menu_view: "BanMenuView") -> None:
        super().__init__(title="Сохранить PUBG профиль")
        self.watcher = watcher
        self.menu_view = menu_view
        self.player_input = discord.ui.TextInput(
            label="Твой PUBG ник",
            placeholder="DiKangPW-122",
            max_length=64,
        )
        self.add_item(self.player_input)

    async def on_submit(self, interaction: discord.Interaction) -> None:
        player_validation = validate_player_name(self.player_input.value)
        platform = "steam"
        await interaction.response.defer()

        if not player_validation.is_valid:
            await self.menu_view.show_profile_panel(
                self.watcher.build_error_embed(player_validation.error or "Укажи PUBG ник.", PLAYER_NAME_HELP)
            )
            return

        player = player_validation.value or ""
        await self.menu_view.show_loading(f"Проверяю профиль `{player}`.")
        status = await self.watcher.safe_fetch_status(player, platform)
        if self.watcher.is_player_not_found(status):
            await self.menu_view.show_profile_panel(
                self.watcher.build_player_not_found_embed(player, platform),
                attachments=self.watcher.build_player_not_found_attachments(),
            )
            return

        if status is None and PUBG_OFFICIAL_API_KEY:
            api_player = await self.watcher.fetch_pubg_api_player(player, platform)
            if api_player is None:
                await self.menu_view.show_profile_panel(self.watcher.build_status_unavailable_embed(player, platform))
                return

        saved_player = await self.watcher.set_saved_profile(interaction.user.id, player)
        refresh_task = self.watcher.schedule_recent_killers_refresh(saved_player, platform)
        self.menu_view.profile_panel_token += 1
        profile_token = self.menu_view.profile_panel_token
        await self.watcher.send_log(f"<@{interaction.user.id}> сохранил PUBG профиль из панели: `{saved_player}`.", discord.Color.green())
        await self.menu_view.show_profile_panel(
            self.watcher.build_profile_saved_embed(
                saved_player,
                status if self.watcher.is_trackable_status(status) else None,
                recent_killers_status=(
                    "Список обновляется в фоне."
                    if refresh_task is not None
                    else "Для списка нужен `PUBG_API_KEY`."
                ),
            ),
            attachments=self.watcher.build_status_attachments(status),
        )
        if refresh_task is not None:
            self.watcher.create_background_task(
                self.menu_view.refresh_profile_panel_after_killers_update(saved_player, status, profile_token),
                name=f"pubg-profile-killers-refresh-{interaction.user.id}",
            )
