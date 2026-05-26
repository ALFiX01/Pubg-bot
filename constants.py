import os
import re
from pathlib import Path

PUBG_CHECK_INTERVAL_HOURS = 6
PUBG_WATCH_DURATION_DAYS = 10
PUBG_BAN_SUBSCRIPTION_DURATION_DAYS = 20
PUBG_SMART_WATCH_DURATION_DAYS = 10
PUBG_SUSPICIOUS_ALERT_THRESHOLD = 45
PUBG_SMART_WATCH_THRESHOLD = 45
PUBG_SUSPICIOUS_ALERT_MAX_PER_USER = 3
PUBG_SUSPICIOUS_SCAN_MAX_KILLERS = 8
PUBG_SUSPICIOUS_SCAN_CONCURRENCY = 1
PUBG_API_URL = "https://pubgbanchecker.com/api/check-ban-clan"
PUBG_OFFICIAL_API_BASE_URL = "https://api.pubg.com"
PUBG_OFFICIAL_API_KEY = os.getenv("PUBG_API_KEY") or os.getenv("PUBG_OFFICIAL_API_KEY")
PUBG_LOOKER_BASE_URL = "https://www.pubglooker.com"
PUBG_LOOKER_PLAYER_URL = f"{PUBG_LOOKER_BASE_URL}/player"
PUBG_ALLOWED_PLATFORMS = {"steam"}
PUBG_NOTIFY_STATUSES = {"temporarily banned", "permanently banned"}
PUBG_RECENT_MATCH_LIMIT = 8
PUBG_RECENT_KILLER_MATCH_LIMIT = 12
PUBG_RECENT_KILLER_SUGGESTION_LIMIT = 12
PUBG_RECENT_KILLER_CACHE_TTL_MINUTES = 5
PUBG_RANKED_HISTORY_LIMIT = 7
PUBG_STATS_CACHE_TTL_MINUTES = 20
PUBG_STATS_NEGATIVE_CACHE_TTL_SECONDS = 90
PUBG_STATS_TRANSIENT_RETRY_DELAY_SECONDS = 1.5
PUBG_STATS_CACHE_MAX_ITEMS = 256
PUBG_MATCH_CACHE_TTL_HOURS = 24
PUBG_MATCH_CACHE_MAX_ITEMS = 1000
PUBG_STATUS_CACHE_TTL_SECONDS = 120
PUBG_STATUS_CACHE_MAX_ITEMS = 1000
PUBG_CHECK_CONCURRENCY = 3
PUBG_OFFICIAL_API_CONCURRENCY = 4
PUBG_OFFICIAL_API_MIN_INTERVAL_SECONDS = 0.12
PUBG_MATCH_ANALYSIS_CONCURRENCY = 4
PUBG_HTTP_TOTAL_TIMEOUT_SECONDS = 20
PUBG_HTTP_CONNECT_TIMEOUT_SECONDS = 8
PUBG_HTTP_MAX_CONNECTIONS = 32
PUBG_HTTP_MAX_CONNECTIONS_PER_HOST = 8
PUBG_HTTP_RETRY_STATUSES = {429, 500, 502, 503, 504}
PUBG_HTTP_RETRY_ATTEMPTS = 2
PUBG_MENU_IMAGE_PATH = Path(__file__).resolve().parent / "assets" / "pubg_ban_menu.png"
PUBG_WATCHER_MENU_IMAGE_PATH = Path(__file__).resolve().parent / "assets" / "watcher-menu.png"
PUBG_PLAYER_NOT_FOUND_IMAGE_PATH = Path(__file__).resolve().parent / "assets" / "player-not-found.png"
PUBG_STATUS_IMAGE_PATHS = {
    "not banned": Path(__file__).resolve().parent / "assets" / "not-banned.png",
    "temporarily banned": Path(__file__).resolve().parent / "assets" / "temporarily-banned.png",
    "permanently banned": Path(__file__).resolve().parent / "assets" / "permanently-banned.png",
}
PUBG_STATUS_LABELS = {
    "not banned": "не забанен",
    "temporarily banned": "временный бан",
    "permanently banned": "перманентный бан",
}
PUBG_BOOST_ITEM_MARKERS = ("Boost", "Adrenaline", "EnergyDrink", "Painkiller")
PUBG_MAX_WATCHES_PER_USER = 5
PUBG_WEAPON_CAMEL_RE = re.compile(r"(?<=[a-z])(?=[A-Z0-9])")
PUBG_WEAPON_ACRONYM_RE = re.compile(r"(?<=[A-Z])(?=[A-Z][a-z])")
PUBG_WEAPON_ALIASES = {
    "AK47": "AKM",
    "WeapAK47": "AKM",
    "AUG": "AUG",
    "WeapAUG": "AUG",
    "AWM": "AWM",
    "WeapAWM": "AWM",
    "BerylM762": "Beryl M762",
    "WeapBerylM762": "Beryl M762",
    "Berreta686": "S686",
    "WeapBerreta686": "S686",
    "Crossbow": "Crossbow",
    "WeapCrossbow": "Crossbow",
    "DP28": "DP-28",
    "WeapDP28": "DP-28",
    "FNFal": "SLR",
    "WeapFNFal": "SLR",
    "G36C": "G36C",
    "WeapG36C": "G36C",
    "Groza": "Groza",
    "WeapGroza": "Groza",
    "HK416": "M416",
    "WeapHK416": "M416",
    "Kar98k": "Kar98k",
    "WeapKar98k": "Kar98k",
    "L6": "Lynx AMR",
    "WeapL6": "Lynx AMR",
    "M16A4": "M16A4",
    "WeapM16A4": "M16A4",
    "M24": "M24",
    "WeapM24": "M24",
    "M249": "M249",
    "WeapM249": "M249",
    "Mini14": "Mini14",
    "WeapMini14": "Mini14",
    "Mk12": "Mk12",
    "WeapMk12": "Mk12",
    "Mk14": "Mk14",
    "WeapMk14": "Mk14",
    "NagantM1895": "R1895",
    "WeapNagantM1895": "R1895",
    "OriginS12": "O12",
    "WeapOriginS12": "O12",
    "QBU88": "QBU",
    "WeapQBU88": "QBU",
    "QBZ95": "QBZ",
    "WeapQBZ95": "QBZ",
    "Saiga12": "S12K",
    "WeapSaiga12": "S12K",
    "Sawnoff": "Sawed-off",
    "WeapSawnoff": "Sawed-off",
    "SCAR-L": "SCAR-L",
    "WeapSCAR-L": "SCAR-L",
    "SKS": "SKS",
    "WeapSKS": "SKS",
    "Thompson": "Tommy Gun",
    "WeapThompson": "Tommy Gun",
    "UZI": "Micro Uzi",
    "WeapUZI": "Micro Uzi",
    "Vector": "Vector",
    "WeapVector": "Vector",
    "VSS": "VSS",
    "WeapVSS": "VSS",
    "Winchester": "Win94",
    "WeapWinchester": "Win94",
    "ProjGrenade": "Frag Grenade",
    "ProjMolotov": "Molotov",
    "ProjStickyGrenade": "Sticky Bomb",
    "ProjC4": "C4",
}
PUBG_MAP_ALIASES = {
    "Baltic_Main": "Erangel",
    "Desert_Main": "Miramar",
    "DihorOtok_Main": "Vikendi",
    "Erangel_Main": "Erangel",
    "Heaven_Main": "Haven",
    "Kiki_Main": "Deston",
    "Neon_Main": "Rondo",
    "Savage_Main": "Sanhok",
    "Summerland_Main": "Karakin",
    "Tiger_Main": "Taego",
}


def read_int_env(name: str, default: int) -> int:
    value = os.getenv(name)
    if value is None or not value.strip():
        return default

    try:
        return int(value)
    except ValueError as error:
        raise RuntimeError(f"Переменная окружения {name} должна быть числом") from error


PUBG_LOG_CHANNEL_ID = read_int_env("PUBG_LOG_CHANNEL_ID", 1505314657173373039)
