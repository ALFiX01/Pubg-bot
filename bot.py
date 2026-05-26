import logging
import os
from pathlib import Path

import discord
from discord import app_commands
from discord.ext import commands

from pubg_watcher import PubgBanWatcher


BASE_DIR = Path(__file__).resolve().parent
DATA_DIR = BASE_DIR / "data"
PUBG_WATCHLIST_PATH = DATA_DIR / "pubg_watchlist.json"
PUBG_PROFILES_PATH = DATA_DIR / "pubg_profiles.json"

DEFAULT_TARGET_GUILD_ID = 977221768571940944
DEFAULT_COMMAND_SYNC_MODE = "guild"
BOT_STATUS = discord.Status.online
BOT_ACTIVITY = discord.Activity(
    type=discord.ActivityType.watching,
    name="PUBG bans",
)


def setup_logging() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s | %(levelname)s | %(name)s | %(message)s",
    )


def read_int_env(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default

    try:
        return int(value)
    except ValueError as error:
        raise RuntimeError(f"Переменная окружения {name} должна быть числом") from error


class PubgBot(commands.Bot):
    def __init__(self) -> None:
        intents = discord.Intents.default()
        intents.guilds = True
        intents.dm_messages = True

        super().__init__(command_prefix=commands.when_mentioned, intents=intents)

        target_guild_id = read_int_env("PUBG_TARGET_GUILD_ID", DEFAULT_TARGET_GUILD_ID)
        self.target_guild_id = target_guild_id
        self.pubg_watcher = PubgBanWatcher(self, PUBG_WATCHLIST_PATH, target_guild_id, PUBG_PROFILES_PATH)

    async def setup_hook(self) -> None:
        self.pubg_watcher.add_app_commands()
        sync_mode = os.getenv("PUBG_COMMAND_SYNC", DEFAULT_COMMAND_SYNC_MODE).strip().lower()
        if sync_mode in {"0", "false", "no", "none", "off", "skip"}:
            logging.info("PUBG slash-команды не синхронизированы: PUBG_COMMAND_SYNC=%s", sync_mode)
        elif sync_mode == "global":
            synced = await self.tree.sync()
            logging.info("Синхронизировано %s глобальных PUBG slash-команд", len(synced))
        elif sync_mode == "guild":
            guild = discord.Object(id=self.target_guild_id)
            self.tree.copy_global_to(guild=guild)
            synced = await self.tree.sync(guild=guild)
            self.tree.clear_commands(guild=None)
            cleared = await self.tree.sync()
            logging.info("Синхронизировано %s guild PUBG slash-команд для %s", len(synced), self.target_guild_id)
            logging.info("Очищено %s глобальных PUBG slash-команд, чтобы не было дублей", len(cleared))
        else:
            raise RuntimeError("PUBG_COMMAND_SYNC должен быть одним из: guild, global, none")
        logging.info("PUBG-бот инициализирован")

    async def on_ready(self) -> None:
        logging.info("Вход выполнен как %s (%s)", self.user, self.user.id if self.user else "n/a")
        await self.change_presence(status=BOT_STATUS, activity=BOT_ACTIVITY)
        self.pubg_watcher.start()

    async def on_app_command_error(
        self,
        interaction: discord.Interaction,
        error: app_commands.AppCommandError,
    ) -> None:
        logging.error("Slash-команда завершилась с ошибкой", exc_info=(type(error), error, error.__traceback__))
        message = "Команда завершилась с ошибкой. Попробуй еще раз позже."
        if interaction.response.is_done():
            await interaction.followup.send(message, ephemeral=True)
            return

        await interaction.response.send_message(message, ephemeral=True)

    async def close(self) -> None:
        await self.pubg_watcher.close()
        await super().close()


def main() -> None:
    setup_logging()
    token = os.getenv("PUBG_DISCORD_TOKEN") or os.getenv("DISCORD_TOKEN")
    if not token:
        raise RuntimeError("Укажите токен PUBG-бота в переменной окружения PUBG_DISCORD_TOKEN")

    bot = PubgBot()
    bot.run(token, log_handler=None)


if __name__ == "__main__":
    main()
