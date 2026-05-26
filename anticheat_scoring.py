import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

from constants import PUBG_MAP_ALIASES


PUBG_ALLOWED_MAP_NAMES = set(PUBG_MAP_ALIASES) | set(PUBG_MAP_ALIASES.values())


def get_mapping(value: object) -> dict[str, Any]:
    return dict(value) if isinstance(value, Mapping) else {}


def get_sequence(value: object) -> list[Any]:
    if isinstance(value, str | bytes | bytearray):
        return []
    return list(value) if isinstance(value, Sequence) else []


def to_float(value: object) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int | float):
        number = float(value)
        return number if math.isfinite(number) else None
    if isinstance(value, str):
        normalized = value.strip().replace("%", "").replace(",", ".")
        if not normalized:
            return None
        try:
            number = float(normalized)
        except ValueError:
            return None
        return number if math.isfinite(number) else None
    return None


def clamp(value: float, low: float = 0.0, high: float = 100.0) -> float:
    return max(low, min(high, value))


def format_reason_number(value: float) -> str:
    return f"{value:.1f}".rstrip("0").rstrip(".")


def clean_map_name(value: object) -> str:
    map_name = str(value or "").strip()
    return PUBG_MAP_ALIASES.get(map_name, map_name.replace("_Main", "").replace("_", " ") or "Unknown")


def is_supported_map_name(value: object) -> bool:
    map_name = str(value or "").strip()
    return bool(map_name) and (map_name in PUBG_ALLOWED_MAP_NAMES or clean_map_name(map_name) in PUBG_ALLOWED_MAP_NAMES)


def get_overall_stats(stats: dict[str, Any]) -> dict[str, Any]:
    for key in ("total_overall_stats", "normal_overall_stats", "ranked_overall_stats"):
        value = get_mapping(stats.get(key))
        if value:
            return value
    return {}


def get_ban_status_floor(ban_status: str | None) -> tuple[int, str | None]:
    normalized = (ban_status or "").strip().lower()
    if not normalized:
        return 0, None
    if "permanent" in normalized or "перманент" in normalized:
        return 92, "текущий бан-статус: перманентный бан"
    if "temporary" in normalized or "temporar" in normalized or "temp" in normalized or "времен" in normalized:
        return 75, "текущий бан-статус: временный бан"
    return 0, None


def normalized_signal(value: float | None, warning: float, high: float) -> float:
    if value is None or value < warning:
        return 0.0
    return clamp((value - warning) / max(1.0, high - warning), 0.0, 1.0)


def weighted_average(items: list[tuple[float, float]]) -> float:
    total_weight = sum(weight for _value, weight in items if weight > 0)
    if total_weight <= 0:
        return 0.0
    return sum(value * weight for value, weight in items if weight > 0) / total_weight


def format_percent_reason(value: float | None) -> str:
    if value is None:
        return "нет данных"
    return f"{format_reason_number(value)}%"


def format_match_count(value: float) -> str:
    count = int(value)
    if count % 10 == 1 and count % 100 != 11:
        suffix = "матч"
    elif 2 <= count % 10 <= 4 and not 12 <= count % 100 <= 14:
        suffix = "матча"
    else:
        suffix = "матчей"
    return f"{count} {suffix}"


def percent_change(current: float | None, baseline: float | None) -> float | None:
    if current is None or baseline is None or baseline <= 0:
        return None
    return (current - baseline) / baseline * 100


def format_change(value: float | None) -> str:
    if value is None:
        return "нет данных"
    sign = "+" if value > 0 else ""
    return f"{sign}{format_reason_number(value)}%"


def add_reason(reasons: list[tuple[float, str]], strength: float, text: str) -> None:
    if strength <= 0 or not text:
        return
    reasons.append((strength, text))


def reason_group(reason: str) -> str:
    normalized = reason.lower()
    if "бан-статус" in normalized:
        return "ban_status"
    if "peer" in normalized or "похож" in normalized or "когорт" in normalized:
        return "peer"
    if "оруж" in normalized or "weapon" in normalized:
        return "weapon"
    if "волатильн" in normalized or "нестабил" in normalized:
        return "volatility"
    if "telemetry" in normalized or "телеметр" in normalized or "полученн" in normalized:
        return "telemetry"
    if "низкий уровень" in normalized:
        return "level"
    if "сезон" in normalized or "скач" in normalized or "внезап" in normalized or "динамик" in normalized or "рост" in normalized:
        return "season_dynamics"
    if "экстремальная ranked-связка" in normalized:
        return "ranked_cluster"
    if "аномальная ranked-эффективность" in normalized:
        return "ranked_cluster"
    if "ranked kda" in normalized and "winrate" in normalized:
        return "ranked_cluster"
    if "ranked adr" in normalized:
        return "ranked_metric"
    if "ranked винрейт" in normalized:
        return "ranked_metric"
    if "последних матч" in normalized:
        return "recent"
    if "пиков" in normalized or "пик " in normalized:
        return "recent_peak"
    if "team" in normalized or "команд" in normalized or "стил" in normalized:
        return "style"
    return normalized.split(" ", 1)[0]


def select_reasons(reasons: list[tuple[float, str]], probability: int) -> list[str]:
    if not reasons:
        return []

    reasons.sort(key=lambda item: item[0], reverse=True)
    if probability < 20 and reasons[0][0] < 0.45:
        return []

    strong_reasons = [(strength, reason) for strength, reason in reasons if strength >= 0.22]
    deduped: list[tuple[float, str]] = []
    used_groups: set[str] = set()
    for strength, reason in strong_reasons:
        group = reason_group(reason)
        if "ranked_cluster" in used_groups and group == "ranked_metric":
            continue
        if group in used_groups:
            continue
        used_groups.add(group)
        deduped.append((strength, reason))

    if len(deduped) >= 2:
        return [reason for _strength, reason in deduped[:2]]
    if deduped and (probability >= 20 or deduped[0][0] >= 0.55):
        return [deduped[0][1]]
    return []


def parse_recent_matches(stats: dict[str, Any]) -> list[dict[str, Any]]:
    parsed = []
    for raw_match in get_sequence(stats.get("match_history")):
        match = get_mapping(raw_match)
        if "placement" in match and is_supported_map_name(match.get("map_name")):
            parsed.append(match)
    return parsed


def parse_ranked_history(stats: dict[str, Any]) -> list[dict[str, Any]]:
    parsed = []
    for raw_season in get_sequence(stats.get("full_history_stats")):
        season = get_mapping(raw_season)
        rounds = to_float(season.get("rounds_played")) or 0.0
        if rounds <= 0:
            continue

        kills = to_float(season.get("kills"))
        headshots = to_float(season.get("headshot_kills"))
        hs_rate = None if not kills else (headshots or 0) / kills * 100
        season_id = str(season.get("season_id") or "").strip()
        season_name = str(season.get("season_display_name") or season_id).strip()
        parsed.append(
            {
                "season": season_name,
                "season_id": season_id,
                "rounds": rounds,
                "adr": to_float(season.get("avg_damage")),
                "kda": to_float(season.get("kda")),
                "win_rate": to_float(season.get("win_rate")),
                "hs_rate": hs_rate,
            }
        )
    return sorted(parsed, key=season_sort_key, reverse=True)


def season_sort_key(season: dict[str, Any]) -> tuple[int, int]:
    text = str(season.get("season_id") or season.get("season") or "")
    match = re.search(r"(\d+)$", text)
    if match is None:
        return (0, 0)
    return (1, int(match.group(1)))


def weighted_metric_average(seasons: list[dict[str, Any]], key: str) -> float | None:
    weighted_sum = 0.0
    total_rounds = 0.0
    for season in seasons:
        value = to_float(season.get(key))
        rounds = to_float(season.get("rounds")) or 0.0
        if value is None or rounds <= 0:
            continue
        weighted_sum += value * rounds
        total_rounds += rounds
    if total_rounds <= 0:
        return None
    return weighted_sum / total_rounds


def calculate_season_dynamics(
    stats: dict[str, Any],
    *,
    level: float | None,
    lifetime_rounds: float,
    ban_status: str | None,
) -> dict[str, Any]:
    history = parse_ranked_history(stats)
    if len(history) < 2:
        return {"score": 0.0, "reasons": [], "floor": 0}

    current = history[0]
    current_rounds = to_float(current.get("rounds")) or 0.0
    if current_rounds < 8:
        return {"score": 0.0, "reasons": [], "floor": 0}

    previous = [season for season in history[1:] if (to_float(season.get("rounds")) or 0.0) >= 8]
    if not previous:
        return {"score": 0.0, "reasons": [], "floor": 0}

    baseline_seasons = previous[:3]
    previous_rounds = sum(to_float(season.get("rounds")) or 0.0 for season in previous)
    baseline_adr = weighted_metric_average(baseline_seasons, "adr")
    baseline_kda = weighted_metric_average(baseline_seasons, "kda")
    baseline_win_rate = weighted_metric_average(baseline_seasons, "win_rate")
    baseline_hs_rate = weighted_metric_average(baseline_seasons, "hs_rate")

    current_adr = to_float(current.get("adr"))
    current_kda = to_float(current.get("kda"))
    current_win_rate = to_float(current.get("win_rate"))
    current_hs_rate = to_float(current.get("hs_rate"))

    adr_change = percent_change(current_adr, baseline_adr)
    kda_change = percent_change(current_kda, baseline_kda)
    win_change = None
    if current_win_rate is not None and baseline_win_rate is not None:
        win_change = current_win_rate - baseline_win_rate
    hs_change = None
    if current_hs_rate is not None and baseline_hs_rate is not None:
        hs_change = current_hs_rate - baseline_hs_rate

    adr_jump = normalized_signal(adr_change, 35, 110)
    kda_jump = normalized_signal(kda_change, 45, 160)
    win_jump = normalized_signal(win_change, 12, 35)
    hs_jump = normalized_signal(hs_change, 8, 22)

    current_strength = weighted_average(
        [
            (normalized_signal(current_adr, 430, 700), 0.42),
            (normalized_signal(current_kda, 3.8, 7.5), 0.34),
            (normalized_signal(current_win_rate, 25, 45), 0.16),
            (normalized_signal(current_hs_rate, 34, 60), 0.08),
        ]
    )
    jump_score = weighted_average(
        [
            (adr_jump, 0.34),
            (kda_jump, 0.34),
            (win_jump, 0.16),
            (hs_jump, 0.16),
        ]
    )

    empty_past_score = 0.0
    baseline_was_weak = (
        (baseline_adr is None or baseline_adr < 320)
        and (baseline_kda is None or baseline_kda < 3.0)
        and previous_rounds >= 20
    )
    current_is_top = (
        (current_adr is not None and current_adr >= 500)
        and (current_kda is not None and current_kda >= 6.0)
        and current_rounds >= 12
    )
    if baseline_was_weak and current_is_top:
        empty_past_score = min(1.0, current_strength + 0.25)

    new_account_score = 0.0
    if current_is_top and (lifetime_rounds < 120 or (level is not None and level < 120)):
        new_account_score = weighted_average(
            [
                (normalized_signal(120 - lifetime_rounds, 20, 110), 0.46),
                (normalized_signal(120 - level, 10, 100) if level is not None else 0.0, 0.28),
                (current_strength, 0.26),
            ]
        )

    temp_ban_dynamics_score = 0.0
    normalized_ban_status = (ban_status or "").strip().lower()
    if "temporary" in normalized_ban_status or "temporar" in normalized_ban_status or "temp" in normalized_ban_status or "времен" in normalized_ban_status:
        temp_ban_dynamics_score = weighted_average(
            [
                (jump_score, 0.55),
                (current_strength, 0.45),
            ]
        )

    score = weighted_average(
        [
            (jump_score, 0.5),
            (empty_past_score, 0.22),
            (new_account_score, 0.18),
            (temp_ban_dynamics_score, 0.1),
        ]
    )

    reasons: list[tuple[float, str]] = []
    if jump_score >= 0.22:
        change_parts = []
        if adr_jump:
            change_parts.append(f"ADR {format_change(adr_change)}")
        if kda_jump:
            change_parts.append(f"KDA {format_change(kda_change)}")
        if hs_jump:
            change_parts.append(f"HS {format_change(hs_change)}")
        if win_jump:
            change_parts.append(f"winrate {format_change(win_change)}")
        add_reason(
            reasons,
            jump_score + 0.12,
            "резкий скачок ranked-сезона: " + ", ".join(change_parts),
        )
    if empty_past_score:
        add_reason(
            reasons,
            empty_past_score + 0.18,
            (
                "внезапный топовый ranked-сезон после слабой истории: "
                f"ADR {format_reason_number(current_adr)} и KDA {format_reason_number(current_kda)}"
            )
            if current_adr is not None and current_kda is not None
            else "",
        )
    if new_account_score:
        add_reason(
            reasons,
            new_account_score + 0.12,
            (
                f"слишком быстрый ranked-рост для нового аккаунта: {format_match_count(current_rounds)} "
                f"в сезоне, уровень {format_reason_number(level)}"
            )
            if level is not None
            else f"слишком быстрый ranked-рост для нового аккаунта: {format_match_count(current_rounds)} в сезоне",
        )
    if temp_ban_dynamics_score:
        add_reason(
            reasons,
            temp_ban_dynamics_score + 0.08,
            "ranked-динамика остаётся сильной при текущем временном бан-статусе",
        )

    floor = 0
    if jump_score >= 0.65 and current_strength >= 0.45 and current_rounds >= 15:
        floor = 38
    if empty_past_score >= 0.65:
        floor = max(floor, 45)
    if new_account_score >= 0.55:
        floor = max(floor, 42)
    if temp_ban_dynamics_score >= 0.5:
        floor = max(floor, 55)

    return {
        "score": clamp(score, 0.0, 1.0),
        "reasons": reasons,
        "floor": floor,
        "current_strength": current_strength,
        "jump": jump_score,
    }


def calculate_confidence(rounds: float, ranked_rounds: float, recent_count: int) -> tuple[float, str]:
    sample_score = 0.0
    if rounds >= 500:
        sample_score += 0.65
    elif rounds >= 250:
        sample_score += 0.55
    elif rounds >= 150:
        sample_score += 0.45
    elif rounds >= 75:
        sample_score += 0.32
    elif rounds >= 30:
        sample_score += 0.2
    elif rounds >= 10:
        sample_score += 0.1

    if ranked_rounds >= 150:
        sample_score += 0.25
    elif ranked_rounds >= 75:
        sample_score += 0.18
    elif ranked_rounds >= 30:
        sample_score += 0.1

    if recent_count >= 10:
        sample_score += 0.1
    elif recent_count >= 5:
        sample_score += 0.06

    confidence_factor = clamp(0.45 + sample_score, 0.45, 1.0)
    if confidence_factor >= 0.85:
        return confidence_factor, "высокая"
    if confidence_factor >= 0.68:
        return confidence_factor, "нормальная"
    if confidence_factor >= 0.55:
        return confidence_factor, "средняя"
    return confidence_factor, "низкая"


def calculate_fresh_account_spike(
    *,
    rounds: float,
    level: float | None,
    adr: float | None,
    kda: float | None,
    hs_rate: float | None,
    recent_count: int,
    recent_avg_damage: float | None,
    recent_max_damage: float | None,
    recent_max_kills: float | None,
) -> dict[str, Any]:
    if rounds > 12 or recent_count <= 0:
        return {"score": 0.0, "floor": 0, "reasons": []}

    new_account_signal = weighted_average(
        [
            (normalized_signal(12 - rounds, 2, 12), 0.58),
            (normalized_signal(35 - level, 5, 35) if level is not None else 0.0, 0.42),
        ]
    )
    spike_score = weighted_average(
        [
            (normalized_signal(recent_max_damage, 800, 1300), 0.36),
            (normalized_signal(recent_max_kills, 4, 12), 0.2),
            (normalized_signal(adr, 420, 700), 0.18),
            (normalized_signal(kda, 5.0, 12.0), 0.16),
            (normalized_signal(hs_rate, 45, 75), 0.1),
        ]
    )
    score = weighted_average(
        [
            (new_account_signal, 0.42),
            (spike_score, 0.58),
        ]
    )
    if score < 0.35:
        return {"score": 0.0, "floor": 0, "reasons": []}

    floor = 0
    if rounds <= 12 and spike_score >= 0.5 and (level is None or level <= 35):
        floor = 35
    if new_account_signal >= 0.72 and score >= 0.45:
        floor = max(floor, 28)
    if new_account_signal >= 0.65 and spike_score >= 0.35:
        floor = max(floor, 28)
    if new_account_signal >= 0.75 and spike_score >= 0.42:
        floor = max(floor, 38)
    if new_account_signal >= 0.85 and spike_score >= 0.55:
        floor = max(floor, 48)

    reasons: list[tuple[float, str]] = []
    damage_text = format_reason_number(recent_max_damage) if recent_max_damage is not None else "нет данных"
    account_text = (
        f"уровень {format_reason_number(level)}"
        if level is not None
        else f"{format_match_count(rounds)} на аккаунте"
    )
    add_reason(
        reasons,
        score + 0.18,
        f"свежий аккаунт с резким пиковым матчем: {account_text}, пик урона {damage_text}",
    )
    if recent_avg_damage is not None and recent_count <= 3 and recent_avg_damage >= 400:
        add_reason(
            reasons,
            score + 0.08,
            f"малая выборка, но высокий средний урон за стартовые матчи: {format_reason_number(recent_avg_damage)}",
        )

    return {"score": clamp(score, 0.0, 1.0), "floor": floor, "reasons": reasons}


def get_peer_band(rounds: float, ranked_rounds: float, level: float | None) -> dict[str, tuple[float, float]]:
    account_is_fresh = rounds < 75 or (level is not None and level < 100)
    account_is_developing = rounds < 250 or ranked_rounds < 60 or (level is not None and level < 250)
    if account_is_fresh:
        return {
            "adr": (330, 560),
            "kda": (2.8, 6.8),
            "win_rate": (18, 42),
            "hs_rate": (32, 58),
            "ranked_adr": (360, 600),
            "ranked_kda": (3.2, 7.8),
            "ranked_win_rate": (24, 52),
            "recent_avg_damage": (430, 760),
        }
    if account_is_developing:
        return {
            "adr": (380, 650),
            "kda": (3.3, 7.4),
            "win_rate": (22, 46),
            "hs_rate": (34, 60),
            "ranked_adr": (400, 690),
            "ranked_kda": (3.6, 8.5),
            "ranked_win_rate": (26, 56),
            "recent_avg_damage": (470, 820),
        }
    return {
        "adr": (450, 760),
        "kda": (4.1, 9.0),
        "win_rate": (28, 55),
        "hs_rate": (38, 66),
        "ranked_adr": (470, 790),
        "ranked_kda": (4.4, 9.8),
        "ranked_win_rate": (32, 62),
        "recent_avg_damage": (520, 900),
    }


def band_signal(value: float | None, band: tuple[float, float]) -> float:
    warning, high = band
    return normalized_signal(value, warning, high)


def calculate_peer_outlier(
    *,
    rounds: float,
    ranked_rounds: float,
    level: float | None,
    adr: float | None,
    kda: float | None,
    win_rate: float | None,
    hs_rate: float | None,
    ranked_adr: float | None,
    ranked_kda: float | None,
    ranked_win_rate: float | None,
    recent_avg_damage: float | None,
) -> dict[str, Any]:
    band = get_peer_band(rounds, ranked_rounds, level)
    ranked_weight = 0.16 if ranked_rounds >= 10 else 0.07
    score = weighted_average(
        [
            (band_signal(adr, band["adr"]), 0.24),
            (band_signal(kda, band["kda"]), 0.18),
            (band_signal(win_rate, band["win_rate"]), 0.08),
            (band_signal(hs_rate, band["hs_rate"]), 0.1),
            (band_signal(ranked_adr, band["ranked_adr"]), ranked_weight),
            (band_signal(ranked_kda, band["ranked_kda"]), ranked_weight),
            (band_signal(ranked_win_rate, band["ranked_win_rate"]), 0.07 if ranked_rounds >= 10 else 0.03),
            (band_signal(recent_avg_damage, band["recent_avg_damage"]), 0.11 if recent_avg_damage is not None else 0.0),
        ]
    )
    if rounds < 10 and ranked_rounds < 10:
        score *= 0.85

    reasons: list[tuple[float, str]] = []
    strongest = max(
        [
            ("ADR", adr, band_signal(adr, band["adr"])),
            ("KDA", kda, band_signal(kda, band["kda"])),
            ("ranked ADR", ranked_adr, band_signal(ranked_adr, band["ranked_adr"])),
            ("ranked KDA", ranked_kda, band_signal(ranked_kda, band["ranked_kda"])),
            ("HS", hs_rate, band_signal(hs_rate, band["hs_rate"])),
        ],
        key=lambda item: item[2],
    )
    if score >= 0.28 and strongest[1] is not None:
        account_text = (
            f"уровень {format_reason_number(level)}, {format_match_count(rounds)}"
            if level is not None
            else format_match_count(rounds)
        )
        add_reason(
            reasons,
            score + 0.12,
            (
                "peer-аномалия для похожего профиля: "
                f"{strongest[0]} {format_reason_number(strongest[1])} при {account_text}"
            ),
        )

    floor = 0
    if score >= 0.72 and (rounds < 120 or (level is not None and level < 140)):
        floor = 36
    if score >= 0.82 and (rounds < 80 or (level is not None and level < 100)):
        floor = 44

    return {"score": clamp(score, 0.0, 1.0), "floor": floor, "reasons": reasons}


PRECISION_WEAPON_MARKERS = (
    "awm",
    "kar98",
    "m24",
    "mosin",
    "lynx",
    "win94",
    "mini14",
    "mini 14",
    "mk12",
    "slr",
    "sks",
    "dragunov",
    "dmr",
    "sniper",
)


def is_precision_weapon(value: object) -> bool:
    weapon = str(value or "").strip().lower().replace("_", " ")
    return any(marker in weapon for marker in PRECISION_WEAPON_MARKERS)


def calculate_weapon_anomalies(stats: dict[str, Any], recent_matches: list[dict[str, Any]]) -> dict[str, Any]:
    raw_weapons = [get_mapping(item) for item in get_sequence(stats.get("weapon_breakdown"))]
    weapons = [weapon for weapon in raw_weapons if weapon]
    if not weapons:
        return {"score": 0.0, "floor": 0, "reasons": []}

    total_kills = sum(to_float(weapon.get("kills")) or 0.0 for weapon in weapons)
    if total_kills <= 0:
        return {"score": 0.0, "floor": 0, "reasons": []}

    top_weapon = max(weapons, key=lambda weapon: to_float(weapon.get("kills")) or 0.0)
    top_name = str(top_weapon.get("weapon_id") or "Unknown")
    top_kills = to_float(top_weapon.get("kills")) or 0.0
    top_damage = to_float(top_weapon.get("damage")) or to_float(top_weapon.get("damage_dealt")) or 0.0
    top_matches = to_float(top_weapon.get("matches")) or float(len(recent_matches) or 0)
    top_kill_share = top_kills / total_kills * 100
    top_damage_per_match = top_damage / top_matches if top_matches > 0 else None
    top_kills_per_match = top_kills / top_matches if top_matches > 0 else None
    sample_factor = clamp(total_kills / 24, 0.35, 1.0)

    concentration_signal = (
        normalized_signal(top_kill_share, 70, 92)
        if total_kills >= 10 and top_kills >= 8
        else 0.0
    )
    damage_efficiency_signal = (
        normalized_signal(top_damage_per_match, 520, 950)
        if top_matches >= 2
        else 0.0
    )
    kill_efficiency_signal = (
        normalized_signal(top_kills_per_match, 4.0, 8.5)
        if top_matches >= 2
        else 0.0
    )
    precision_signal = 0.0
    if is_precision_weapon(top_name) and top_kills >= 6:
        precision_signal = weighted_average(
            [
                (normalized_signal(top_kill_share, 45, 75), 0.5),
                (normalized_signal(top_damage_per_match, 420, 780), 0.28),
                (normalized_signal(top_kills_per_match, 2.8, 6.5), 0.22),
            ]
        )

    score = weighted_average(
        [
            (concentration_signal, 0.35),
            (damage_efficiency_signal, 0.26),
            (kill_efficiency_signal, 0.22),
            (precision_signal, 0.17),
        ]
    )
    score *= sample_factor

    reasons: list[tuple[float, str]] = []
    if score >= 0.24:
        details = [f"{format_reason_number(top_kills)} убийств"]
        if top_damage_per_match is not None:
            details.append(f"{format_reason_number(top_damage_per_match)} урона/матч")
        add_reason(
            reasons,
            score + 0.1,
            f"оружейная аномалия: {top_name} даёт {format_reason_number(top_kill_share)}% убийств ({', '.join(details)})",
        )

    return {"score": clamp(score, 0.0, 1.0), "floor": 0, "reasons": reasons}


def calculate_recent_volatility(recent_matches: list[dict[str, Any]]) -> dict[str, Any]:
    if len(recent_matches) < 3:
        return {"score": 0.0, "floor": 0, "reasons": []}

    damages = [to_float(match.get("damage_dealt")) or 0.0 for match in recent_matches]
    kills = [to_float(match.get("kills")) or 0.0 for match in recent_matches]
    placements = [to_float(match.get("placement")) for match in recent_matches]
    avg_damage = sum(damages) / len(damages)
    max_damage = max(damages)
    max_kills = max(kills)
    strong_share = sum(1 for damage in damages if damage >= 650) / len(damages) * 100
    avg_kills = sum(kills) / len(kills)
    damage_variance = sum((damage - avg_damage) ** 2 for damage in damages) / len(damages)
    damage_cv = math.sqrt(damage_variance) / avg_damage if avg_damage > 0 else 0.0
    kill_spike_ratio = max_kills / avg_kills if avg_kills > 0 else 0.0
    win_rate = sum(1 for placement in placements if placement == 1) / len(recent_matches) * 100

    score = weighted_average(
        [
            (normalized_signal(max_damage, 1100, 1800), 0.28),
            (normalized_signal(max_kills, 11, 22), 0.24),
            (normalized_signal(strong_share, 40, 75), 0.2),
            (normalized_signal(damage_cv, 0.9, 1.8) if avg_damage >= 220 else 0.0, 0.16),
            (normalized_signal(kill_spike_ratio, 2.8, 5.0) if avg_kills >= 1.5 else 0.0, 0.07),
            (normalized_signal(win_rate, 35, 70) if len(recent_matches) >= 5 else 0.0, 0.05),
        ]
    )

    reasons: list[tuple[float, str]] = []
    if score >= 0.25:
        add_reason(
            reasons,
            score + 0.08,
            (
                "волатильность последних матчей: "
                f"пик {format_reason_number(max_damage)} урона и {format_reason_number(max_kills)} убийств"
            ),
        )

    floor = 0
    if score >= 0.75 and len(recent_matches) >= 5:
        floor = 34

    return {"score": clamp(score, 0.0, 1.0), "floor": floor, "reasons": reasons}


def calculate_telemetry_context(recent_matches: list[dict[str, Any]]) -> dict[str, Any]:
    telemetry_matches = [match for match in recent_matches if get_mapping(match.get("telemetry"))]
    if len(telemetry_matches) < 2:
        return {"score": 0.0, "floor": 0, "reasons": []}

    total_damage_dealt = 0.0
    total_damage_taken = 0.0
    total_knocks = 0.0
    total_kills = 0.0
    low_movement_high_damage = 0
    for match in telemetry_matches:
        telemetry = get_mapping(match.get("telemetry"))
        damage_dealt = (
            to_float(telemetry.get("damage_dealt"))
            or to_float(match.get("damage_dealt"))
            or 0.0
        )
        damage_taken = to_float(telemetry.get("damage_taken")) or 0.0
        kills = to_float(match.get("kills")) or 0.0
        total_damage_dealt += damage_dealt
        total_damage_taken += damage_taken
        total_knocks += to_float(telemetry.get("knocks")) or 0.0
        total_kills += kills
        distance = (
            (to_float(match.get("walk_distance")) or 0.0)
            + (to_float(match.get("ride_distance")) or 0.0)
            + (to_float(match.get("swim_distance")) or 0.0)
        )
        if damage_dealt >= 550 and 0 < distance < 550:
            low_movement_high_damage += 1

    match_count = len(telemetry_matches)
    avg_damage = total_damage_dealt / match_count
    damage_ratio = total_damage_dealt / total_damage_taken if total_damage_taken > 0 else None
    knocks_per_match = total_knocks / match_count
    kills_per_match = total_kills / match_count
    low_movement_share = low_movement_high_damage / match_count * 100

    score = weighted_average(
        [
            (normalized_signal(damage_ratio, 5.0, 12.0) if total_damage_dealt >= 900 else 0.0, 0.36),
            (normalized_signal(knocks_per_match, 2.8, 6.5), 0.22),
            (normalized_signal(kills_per_match, 3.5, 8.0), 0.18),
            (normalized_signal(avg_damage, 520, 900), 0.16),
            (normalized_signal(low_movement_share, 35, 70) if avg_damage >= 420 else 0.0, 0.08),
        ]
    )

    reasons: list[tuple[float, str]] = []
    if score >= 0.26:
        ratio_text = format_reason_number(damage_ratio) if damage_ratio is not None else "нет данных"
        add_reason(
            reasons,
            score + 0.08,
            (
                "telemetry-аномалия боя: "
                f"урон/полученный урон {ratio_text}, knocks/матч {format_reason_number(knocks_per_match)}"
            ),
        )

    return {"score": clamp(score, 0.0, 1.0), "floor": 0, "reasons": reasons}


def score_anticheat_probability(
    stats: dict[str, Any] | None,
    ban_status: str | None = None,
) -> dict[str, Any] | None:
    if stats is None:
        status_floor, status_reason = get_ban_status_floor(ban_status)
        if not status_floor:
            return None
        return {
            "probability": status_floor,
            "label": "высокая",
            "confidence": "высокая",
            "reasons": [status_reason] if status_reason else [],
            "components": {},
        }

    overall = get_overall_stats(stats)
    if not overall:
        return None

    ranked = get_mapping(stats.get("latest_stats")) or get_mapping(stats.get("ranked_overall_stats"))
    mastery = get_mapping(stats.get("survival_mastery"))
    recent_matches = parse_recent_matches(stats)

    rounds = to_float(overall.get("rounds_played")) or 0.0
    kills = to_float(overall.get("kills"))
    headshots = to_float(overall.get("headshot_kills"))
    hs_rate = None if not kills else (headshots or 0) / kills * 100
    adr = to_float(overall.get("avg_damage"))
    kda = to_float(overall.get("kda"))
    win_rate = to_float(overall.get("win_rate"))
    longest_kill = to_float(overall.get("longest_kill"))

    ranked_rounds = to_float(ranked.get("rounds_played")) or 0.0
    ranked_adr = to_float(ranked.get("avg_damage"))
    ranked_kda = to_float(ranked.get("kda"))
    ranked_win_rate = to_float(ranked.get("win_rate"))
    level = to_float(mastery.get("level"))
    season_dynamics = calculate_season_dynamics(
        stats,
        level=level,
        lifetime_rounds=rounds,
        ban_status=ban_status,
    )
    season_score = to_float(season_dynamics.get("score")) or 0.0

    reasons: list[tuple[float, str]] = []

    adr_signal = normalized_signal(adr, 430, 700)
    kda_signal = normalized_signal(kda, 3.8, 7.5)
    win_signal = normalized_signal(win_rate, 24, 45)
    hs_signal = normalized_signal(hs_rate, 34, 60)
    longest_signal = normalized_signal(longest_kill, 550, 1100)

    ranked_adr_signal = normalized_signal(ranked_adr, 430, 700)
    ranked_kda_signal = normalized_signal(ranked_kda, 3.8, 7.5)
    ranked_win_signal = normalized_signal(ranked_win_rate, 25, 45)

    aim_score = weighted_average(
        [
            (hs_signal, 0.52),
            (longest_signal, 0.18),
            (ranked_adr_signal, 0.16),
            (adr_signal, 0.14),
        ]
    )
    combat_score = weighted_average(
        [
            (adr_signal, 0.38),
            (kda_signal, 0.28),
            (win_signal, 0.16),
            (ranked_adr_signal, 0.1),
            (ranked_kda_signal, 0.08),
        ]
    )
    ranked_score = weighted_average(
        [
            (ranked_adr_signal, 0.42),
            (ranked_kda_signal, 0.34),
            (ranked_win_signal, 0.24),
        ]
    )
    low_level_signal = 0.0
    if level is not None:
        if level < 80:
            low_level_signal = 1.0
        elif level < 150:
            low_level_signal = 0.75
        elif level < 250:
            low_level_signal = 0.45

    recent_score = 0.0
    recent_avg_damage = None
    recent_max_damage = None
    recent_max_kills = None
    strong_recent_matches = 0
    recent_win_count = 0
    low_damage_win_count = 0
    team_style_score = 0.0
    if recent_matches:
        damages = [to_float(match.get("damage_dealt")) or 0.0 for match in recent_matches]
        match_kills = [to_float(match.get("kills")) or 0.0 for match in recent_matches]
        placements = [to_float(match.get("placement")) for match in recent_matches]
        recent_avg_damage = sum(damages) / len(damages)
        recent_max_damage = max(damages)
        recent_max_kills = max(match_kills)
        strong_recent_matches = sum(1 for damage in damages if damage >= 650)
        recent_win_count = sum(1 for placement in placements if placement == 1)
        low_damage_win_count = sum(
            1
            for match, placement in zip(recent_matches, placements, strict=False)
            if placement == 1 and (to_float(match.get("damage_dealt")) or 0.0) < 400
        )
        recent_score = weighted_average(
            [
                (normalized_signal(recent_avg_damage, 500, 850), 0.42),
                (normalized_signal(recent_max_damage, 1000, 1700), 0.24),
                (normalized_signal(recent_max_kills, 10, 20), 0.2),
                (normalized_signal(strong_recent_matches / len(damages) * 100, 25, 60), 0.14),
            ]
        )
        if recent_win_count >= 2:
            low_damage_win_rate = low_damage_win_count / len(recent_matches) * 100
            low_damage_win_share = low_damage_win_count / recent_win_count * 100
            team_style_score = weighted_average(
                [
                    (normalized_signal(low_damage_win_rate, 30, 70), 0.55),
                    (normalized_signal(low_damage_win_share, 60, 100), 0.45),
                ]
            )

    level_score = 0.0
    high_stat_score = max(ranked_score, combat_score, recent_score)
    if low_level_signal and high_stat_score >= 0.35:
        level_score = low_level_signal * high_stat_score

    consistency_score = 0.0
    if adr_signal and kda_signal:
        consistency_score += min(adr_signal, kda_signal) * 0.35
    if ranked_adr_signal and ranked_kda_signal:
        consistency_score += min(ranked_adr_signal, ranked_kda_signal) * 0.3
    if adr_signal and ranked_adr_signal:
        consistency_score += min(adr_signal, ranked_adr_signal) * 0.18
    if hs_signal and (adr_signal or ranked_adr_signal):
        consistency_score += min(hs_signal, max(adr_signal, ranked_adr_signal)) * 0.17
    consistency_score = clamp(consistency_score, 0.0, 1.0)

    peer_outlier = calculate_peer_outlier(
        rounds=rounds,
        ranked_rounds=ranked_rounds,
        level=level,
        adr=adr,
        kda=kda,
        win_rate=win_rate,
        hs_rate=hs_rate,
        ranked_adr=ranked_adr,
        ranked_kda=ranked_kda,
        ranked_win_rate=ranked_win_rate,
        recent_avg_damage=recent_avg_damage,
    )
    peer_score = to_float(peer_outlier.get("score")) or 0.0
    weapon_anomalies = calculate_weapon_anomalies(stats, recent_matches)
    weapon_score = to_float(weapon_anomalies.get("score")) or 0.0
    volatility = calculate_recent_volatility(recent_matches)
    volatility_score = to_float(volatility.get("score")) or 0.0
    telemetry_context = calculate_telemetry_context(recent_matches)
    telemetry_score = to_float(telemetry_context.get("score")) or 0.0

    add_reason(reasons, adr_signal, f"высокий lifetime ADR {format_reason_number(adr)}" if adr is not None else "")
    add_reason(reasons, kda_signal, f"высокий lifetime KDA {format_reason_number(kda)}" if kda is not None else "")
    add_reason(reasons, hs_signal, f"высокий HS% {format_percent_reason(hs_rate)}")
    add_reason(reasons, ranked_adr_signal, f"ranked ADR {format_reason_number(ranked_adr)}" if ranked_adr is not None else "")
    if ranked_kda_signal and ranked_win_signal:
        add_reason(
            reasons,
            min(ranked_kda_signal, ranked_win_signal) + 0.15,
            (
                f"ranked KDA {format_reason_number(ranked_kda)} при winrate "
                f"{format_percent_reason(ranked_win_rate)} за {format_match_count(ranked_rounds)}"
            ),
        )
    else:
        add_reason(reasons, ranked_kda_signal, f"ranked KDA {format_reason_number(ranked_kda)}" if ranked_kda is not None else "")
        add_reason(reasons, ranked_win_signal, f"ranked винрейт {format_percent_reason(ranked_win_rate)}")
    add_reason(
        reasons,
        recent_score,
        f"сильная серия последних матчей: средний урон {format_reason_number(recent_avg_damage)}"
        if recent_avg_damage is not None
        else "",
    )
    add_reason(
        reasons,
        normalized_signal(recent_max_damage, 1000, 1700),
        f"пиковый урон в последних матчах {format_reason_number(recent_max_damage)}"
        if recent_max_damage is not None
        else "",
    )
    add_reason(
        reasons,
        normalized_signal(recent_max_kills, 10, 20),
        f"пик убийств в последних матчах {format_reason_number(recent_max_kills)}"
        if recent_max_kills is not None
        else "",
    )
    if team_style_score:
        add_reason(
            reasons,
            team_style_score,
            (
                f"{low_damage_win_count}/{len(recent_matches)} последних матчей выиграны "
                "при уроне ниже 400: похоже на эффективность команды/стиля"
            ),
        )
    if level_score:
        add_reason(
            reasons,
            level_score + 0.1,
            (
                f"низкий уровень {format_reason_number(level)} при сильной статистике"
                if level is not None
                else ""
            ),
        )
    fresh_account_spike = calculate_fresh_account_spike(
        rounds=rounds,
        level=level,
        adr=adr,
        kda=kda,
        hs_rate=hs_rate,
        recent_count=len(recent_matches),
        recent_avg_damage=recent_avg_damage,
        recent_max_damage=recent_max_damage,
        recent_max_kills=recent_max_kills,
    )
    fresh_account_score = to_float(fresh_account_spike.get("score")) or 0.0
    for strength, reason in get_sequence(fresh_account_spike.get("reasons")):
        add_reason(reasons, to_float(strength) or 0.0, str(reason))
    for strength, reason in get_sequence(season_dynamics.get("reasons")):
        add_reason(reasons, to_float(strength) or 0.0, str(reason))
    for analysis in (peer_outlier, weapon_anomalies, volatility, telemetry_context):
        for strength, reason in get_sequence(analysis.get("reasons")):
            add_reason(reasons, to_float(strength) or 0.0, str(reason))
    add_reason(reasons, consistency_score, "несколько боевых метрик одновременно выше нормы")

    base_score = weighted_average(
        [
            (aim_score, 0.24),
            (combat_score, 0.28),
            (ranked_score, 0.18 if ranked else 0.0),
            (recent_score, 0.14 if recent_matches else 0.0),
            (season_score, 0.12 if season_score else 0.0),
            (team_style_score, 0.06 if recent_matches else 0.0),
            (level_score, 0.1),
            (consistency_score, 0.16),
            (fresh_account_score, 0.14 if fresh_account_score else 0.0),
            (peer_score, 0.12 if peer_score else 0.0),
            (weapon_score, 0.08 if weapon_score else 0.0),
            (volatility_score, 0.08 if volatility_score else 0.0),
            (telemetry_score, 0.08 if telemetry_score else 0.0),
        ]
    )

    synergy = 0.0
    if adr_signal >= 0.45 and kda_signal >= 0.45:
        synergy += 0.08
    if ranked_adr_signal >= 0.45 and ranked_kda_signal >= 0.45:
        synergy += 0.08
    if hs_signal >= 0.45 and max(adr_signal, ranked_adr_signal) >= 0.45:
        synergy += 0.07
    if recent_score >= 0.5 and max(combat_score, ranked_score) >= 0.45:
        synergy += 0.05
    if level_score >= 0.35 and max(ranked_score, combat_score) >= 0.5:
        synergy += 0.06
    if season_score >= 0.5 and max(ranked_score, combat_score) >= 0.4:
        synergy += 0.05
    if peer_score >= 0.5 and season_score >= 0.35:
        synergy += 0.05
    if peer_score >= 0.5 and max(ranked_score, combat_score) >= 0.45:
        synergy += 0.04
    if weapon_score >= 0.45 and recent_score >= 0.45:
        synergy += 0.05
    if weapon_score >= 0.45 and level_score >= 0.35:
        synergy += 0.04
    if volatility_score >= 0.5 and recent_score >= 0.45:
        synergy += 0.03
    if telemetry_score >= 0.45 and max(combat_score, recent_score) >= 0.45:
        synergy += 0.04
    synergy = clamp(synergy, 0.0, 0.35)

    confidence_factor, confidence = calculate_confidence(rounds, ranked_rounds, len(recent_matches))
    probability = round(clamp((base_score + synergy) * 100 * confidence_factor, 0, 95))
    fresh_account_floor = to_float(fresh_account_spike.get("floor")) or 0.0
    if fresh_account_floor:
        probability = max(probability, round(clamp(fresh_account_floor, 0, 70)))
    season_floor = to_float(season_dynamics.get("floor")) or 0.0
    if season_floor:
        if ranked_rounds < 10:
            season_floor -= 8
        elif ranked_rounds < 25:
            season_floor -= 4
        probability = max(probability, round(clamp(season_floor, 0, 90)))
    peer_floor = to_float(peer_outlier.get("floor")) or 0.0
    if peer_floor and max(season_score, ranked_score, combat_score, recent_score) >= 0.35:
        probability = max(probability, round(clamp(peer_floor, 0, 55)))
    volatility_floor = to_float(volatility.get("floor")) or 0.0
    if volatility_floor and max(recent_score, combat_score) >= 0.45:
        probability = max(probability, round(clamp(volatility_floor, 0, 45)))
    if weapon_score >= 0.55 and recent_score >= 0.5 and level_score >= 0.35:
        probability = max(probability, 52)
    if weapon_score >= 0.65 and recent_score >= 0.55 and level_score >= 0.45:
        probability = max(probability, 65)
    if telemetry_score >= 0.62 and recent_score >= 0.5 and level_score >= 0.35:
        probability = max(probability, 58)

    ranked_cluster_floor = 0
    if ranked_kda is not None and ranked_win_rate is not None:
        if ranked_kda >= 8 and ranked_win_rate >= 55:
            ranked_cluster_floor = 32
            add_reason(
                reasons,
                1.1,
                (
                    f"аномальная ranked-эффективность: KDA {format_reason_number(ranked_kda)} "
                    f"и winrate {format_percent_reason(ranked_win_rate)}"
                ),
            )
        if ranked_kda >= 12 and ranked_win_rate >= 65:
            ranked_cluster_floor = 42
        if ranked_kda >= 16 and ranked_win_rate >= 75:
            ranked_cluster_floor = 50

    if ranked_adr is not None and ranked_kda is not None and ranked_win_rate is not None:
        if ranked_adr >= 500 and ranked_kda >= 8 and ranked_win_rate >= 45:
            ranked_cluster_floor = max(ranked_cluster_floor, 45)
            add_reason(
                reasons,
                1.2,
                (
                    f"экстремальная ranked-связка: ADR {format_reason_number(ranked_adr)}, "
                    f"KDA {format_reason_number(ranked_kda)}, winrate {format_percent_reason(ranked_win_rate)}"
                ),
            )
        if ranked_adr >= 550 and ranked_kda >= 10 and ranked_win_rate >= 55:
            ranked_cluster_floor = max(ranked_cluster_floor, 60)
        if ranked_adr >= 550 and ranked_kda >= 20 and ranked_win_rate >= 70:
            ranked_cluster_floor = max(ranked_cluster_floor, 82)
        if ranked_adr >= 650 and ranked_kda >= 10 and ranked_win_rate >= 55:
            ranked_cluster_floor = max(ranked_cluster_floor, 70)
        if ranked_adr >= 650 and ranked_kda >= 20 and ranked_win_rate >= 70:
            ranked_cluster_floor = max(ranked_cluster_floor, 88)

    if ranked_cluster_floor:
        if ranked_rounds < 10:
            ranked_cluster_floor -= 12
        elif ranked_rounds < 25:
            ranked_cluster_floor -= 6
        elif ranked_rounds < 50 and ranked_cluster_floor >= 80:
            ranked_cluster_floor -= 4
        probability = max(probability, ranked_cluster_floor)

    status_floor, status_reason = get_ban_status_floor(ban_status)
    if status_floor:
        probability = max(probability, status_floor)
        if status_reason:
            add_reason(reasons, 1.35, status_reason)

    if probability >= 65:
        label = "высокая"
    elif probability >= 40:
        label = "повышенная"
    elif probability >= 20:
        label = "умеренная"
    else:
        label = "низкая"

    return {
        "probability": probability,
        "label": label,
        "confidence": confidence,
        "reasons": select_reasons(reasons, probability),
        "components": {
            "aim": round(aim_score * 100),
            "combat": round(combat_score * 100),
            "ranked": round(ranked_score * 100),
            "recent": round(recent_score * 100),
            "season": round(season_score * 100),
            "style": round(team_style_score * 100),
            "level": round(level_score * 100),
            "consistency": round(consistency_score * 100),
            "peer": round(peer_score * 100),
            "weapon": round(weapon_score * 100),
            "volatility": round(volatility_score * 100),
            "telemetry": round(telemetry_score * 100),
        },
    }
