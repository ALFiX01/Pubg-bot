import json
import logging
import os
import time
from contextlib import suppress
from pathlib import Path
from typing import Any

from constants import PUBG_MAX_WATCHES_PER_USER
from models import PubgProfiles, PubgSuspiciousAlerts, PubgWatchlist, normalize_watch_item
from player_names import validate_player_name


def write_json_atomic(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temp_path = path.with_name(f".{path.name}.{os.getpid()}.{time.monotonic_ns()}.tmp")
    try:
        with temp_path.open("x", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, indent=2)
            file.flush()
            os.fsync(file.fileno())
        temp_path.replace(path)
    except Exception:
        with suppress(OSError):
            temp_path.unlink()
        raise


def load_pubg_watchlist(path: Path) -> PubgWatchlist:
    if not path.exists():
        return {}

    try:
        with path.open("r", encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, json.JSONDecodeError):
        logging.exception("Не удалось прочитать PUBG watchlist %s", path)
        return {}

    if not isinstance(data, dict):
        return {}

    watchlist: PubgWatchlist = {}
    for user_id, raw_items in data.items():
        if not isinstance(user_id, str) or not user_id.isdigit():
            continue

        item_list = raw_items if isinstance(raw_items, list) else [raw_items]
        cleaned_items = []
        seen_keys: set[tuple[str, str]] = set()
        for raw_item in item_list:
            item = normalize_watch_item(raw_item)
            if item is None:
                continue

            key = (item["platform"], item["player"].lower())
            if key in seen_keys:
                continue

            seen_keys.add(key)
            cleaned_items.append(item)
            if len(cleaned_items) >= PUBG_MAX_WATCHES_PER_USER:
                break

        if cleaned_items:
            watchlist[user_id] = cleaned_items

    return watchlist


def write_pubg_watchlist(path: Path, watchlist: PubgWatchlist) -> None:
    write_json_atomic(path, watchlist)


def load_pubg_profiles(path: Path) -> PubgProfiles:
    if not path.exists():
        return {}

    try:
        with path.open("r", encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, json.JSONDecodeError):
        logging.exception("Не удалось прочитать PUBG profiles %s", path)
        return {}

    if not isinstance(data, dict):
        return {}

    profiles: PubgProfiles = {}
    for user_id, player in data.items():
        player_validation = validate_player_name(player)
        if isinstance(user_id, str) and user_id.isdigit() and player_validation.is_valid:
            profiles[user_id] = player_validation.value or ""
    return profiles


def write_pubg_profiles(path: Path, profiles: PubgProfiles) -> None:
    write_json_atomic(path, profiles)


def load_pubg_suspicious_alerts(path: Path) -> PubgSuspiciousAlerts:
    if not path.exists():
        return {}

    try:
        with path.open("r", encoding="utf-8") as file:
            data = json.load(file)
    except (OSError, json.JSONDecodeError):
        logging.exception("Не удалось прочитать PUBG suspicious alerts %s", path)
        return {}

    if not isinstance(data, dict):
        return {}

    alerts: PubgSuspiciousAlerts = {}
    for user_id, raw_alerts in data.items():
        if not isinstance(user_id, str) or not user_id.isdigit() or not isinstance(raw_alerts, dict):
            continue

        user_alerts = {}
        for player_key, raw_alert in raw_alerts.items():
            if not isinstance(player_key, str) or not isinstance(raw_alert, dict):
                continue

            player = raw_alert.get("player")
            profile_player = raw_alert.get("profile_player")
            notified_at = raw_alert.get("notified_at")
            probability = raw_alert.get("probability", 0)
            label = raw_alert.get("label", "")
            reasons = raw_alert.get("reasons", [])
            if not isinstance(player, str) or not player.strip():
                continue
            if not isinstance(profile_player, str):
                profile_player = ""
            if not isinstance(notified_at, str):
                notified_at = ""
            if isinstance(probability, bool) or not isinstance(probability, int):
                probability = 0
            if not isinstance(label, str):
                label = ""
            if not isinstance(reasons, list):
                reasons = []

            user_alerts[player_key.lower()] = {
                "player": player.strip()[:64],
                "profile_player": profile_player.strip()[:64],
                "notified_at": notified_at,
                "probability": max(0, min(probability, 100)),
                "label": label.strip()[:32],
                "reasons": [str(reason)[:160] for reason in reasons if str(reason).strip()][:3],
            }

        if user_alerts:
            alerts[user_id] = user_alerts
    return alerts


def write_pubg_suspicious_alerts(path: Path, alerts: PubgSuspiciousAlerts) -> None:
    write_json_atomic(path, alerts)
