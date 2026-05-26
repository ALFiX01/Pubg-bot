import re
import unicodedata
from dataclasses import dataclass


PUBG_PLAYER_NAME_MIN_LENGTH = 2
PUBG_PLAYER_NAME_MAX_LENGTH = 64
PUBG_PLAYER_NAME_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_-]{1,63}$")
PLAYER_NAME_HELP = "Используй латиницу, цифры, `_` или `-`, без пробелов, ссылок и Discord-упоминаний."


@dataclass(frozen=True, slots=True)
class PlayerNameValidation:
    value: str | None
    error: str | None = None

    @property
    def is_valid(self) -> bool:
        return self.value is not None and self.error is None


def normalize_player_name(value: object) -> str:
    text = unicodedata.normalize("NFKC", str(value or ""))
    return "".join(character for character in text.strip() if character.isprintable())


def validate_player_name(value: object) -> PlayerNameValidation:
    player = normalize_player_name(value)
    if not player:
        return PlayerNameValidation(None, "Укажи PUBG ник.")

    if len(player) < PUBG_PLAYER_NAME_MIN_LENGTH:
        return PlayerNameValidation(None, "PUBG ник слишком короткий.")

    if len(player) > PUBG_PLAYER_NAME_MAX_LENGTH:
        return PlayerNameValidation(None, f"PUBG ник должен быть не длиннее {PUBG_PLAYER_NAME_MAX_LENGTH} символов.")

    lowered = player.lower()
    if "://" in lowered or lowered.startswith(("http", "www.")):
        return PlayerNameValidation(None, "Вместо ссылки нужен точный PUBG ник.")

    if any(character.isspace() for character in player):
        return PlayerNameValidation(None, "PUBG ник не должен содержать пробелы.")

    if any(character in player for character in ("`", "<", ">", "@", "/", "\\")):
        return PlayerNameValidation(None, "PUBG ник содержит символы, которые нельзя безопасно проверить.")

    if PUBG_PLAYER_NAME_PATTERN.fullmatch(player) is None:
        return PlayerNameValidation(None, PLAYER_NAME_HELP)

    return PlayerNameValidation(player)
