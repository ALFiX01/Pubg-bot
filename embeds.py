from pathlib import Path

import discord

from constants import PUBG_STATUS_IMAGE_PATHS


def get_status_badge(normalized_status: str) -> str:
    if normalized_status == "permanently banned":
        return "🔴 Перманентный бан"
    if normalized_status == "temporarily banned":
        return "🟠 Временный бан"
    if normalized_status == "not banned":
        return "🟢 Без бана"
    return "⚪ Статус неизвестен"


def get_status_prefix(normalized_status: str) -> str:
    if normalized_status == "permanently banned":
        return "🔴"
    if normalized_status == "temporarily banned":
        return "🟠"
    if normalized_status == "not banned":
        return "🟢"
    return "⚪"


def get_status_color(normalized_status: str) -> discord.Color:
    if normalized_status == "permanently banned":
        return discord.Color.red()
    if normalized_status == "temporarily banned":
        return discord.Color.orange()
    if normalized_status == "not banned":
        return discord.Color.green()
    return discord.Color.dark_grey()


def get_status_image_path(normalized_status: str) -> Path | None:
    return PUBG_STATUS_IMAGE_PATHS.get(normalized_status)
