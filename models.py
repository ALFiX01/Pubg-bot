import datetime as dt
from dataclasses import dataclass
from enum import StrEnum
from typing import Any, NotRequired, TypedDict

from constants import PUBG_ALLOWED_PLATFORMS, PUBG_WATCH_DURATION_DAYS
from player_names import validate_player_name

class PubgBanStatus(StrEnum):
    NOT_BANNED = "not banned"
    TEMPORARILY_BANNED = "temporarily banned"
    PERMANENTLY_BANNED = "permanently banned"
    PLAYER_NOT_FOUND = "player not found"
    NOT_FOUND = "not found"

    @classmethod
    def from_value(cls, value: str | None) -> "PubgBanStatus | None":
        normalized = (value or "").strip().lower()
        return PUBG_BAN_STATUS_BY_VALUE.get(normalized)

    @property
    def is_trackable(self) -> bool:
        return self in {
            PubgBanStatus.NOT_BANNED,
            PubgBanStatus.TEMPORARILY_BANNED,
            PubgBanStatus.PERMANENTLY_BANNED,
        }

    @property
    def should_notify(self) -> bool:
        return self in {
            PubgBanStatus.TEMPORARILY_BANNED,
            PubgBanStatus.PERMANENTLY_BANNED,
        }


PUBG_BAN_STATUS_BY_VALUE = {status.value: status for status in PubgBanStatus}


class PubgWatchState(TypedDict):
    player: str
    platform: str
    notified: bool
    notified_statuses: list[str]
    last_status: str
    last_checked: str
    created_at: str
    expires_at: str
    watch_type: NotRequired[str]
    source_player: NotRequired[str]
    risk_score: NotRequired[int]
    risk_label: NotRequired[str]
    risk_reasons: NotRequired[list[str]]


PubgWatchlist = dict[str, list[PubgWatchState]]
PubgProfiles = dict[str, str]


class PubgSuspiciousAlertState(TypedDict):
    player: str
    profile_player: str
    notified_at: str
    probability: int
    label: str
    reasons: list[str]


PubgSuspiciousAlerts = dict[str, dict[str, PubgSuspiciousAlertState]]


@dataclass(slots=True)
class PubgWatchItem:
    player: str
    platform: str = "steam"
    notified: bool = False
    notified_statuses: list[str] | None = None
    last_status: str = ""
    last_checked: str = ""
    created_at: str = ""
    expires_at: str = ""
    watch_type: str = "manual"
    source_player: str = ""
    risk_score: int = 0
    risk_label: str = ""
    risk_reasons: list[str] | None = None

    @classmethod
    def from_raw(cls, item: object) -> "PubgWatchItem | None":
        if not isinstance(item, dict):
            return None

        player = item.get("player")
        platform = item.get("platform", "steam")
        player_validation = validate_player_name(player)
        if not player_validation.is_valid:
            return None
        if not isinstance(platform, str) or platform not in PUBG_ALLOWED_PLATFORMS:
            platform = "steam"

        notified = item.get("notified", False)
        notified_statuses = item.get("notified_statuses", [])
        last_status = item.get("last_status", "")
        last_checked = item.get("last_checked", "")
        created_at = item.get("created_at", "")
        expires_at = item.get("expires_at", "")
        watch_type = item.get("watch_type", "manual")
        source_player = item.get("source_player", "")
        risk_score = item.get("risk_score", 0)
        risk_label = item.get("risk_label", "")
        risk_reasons = item.get("risk_reasons", [])
        if not isinstance(notified_statuses, list):
            notified_statuses = []
        if watch_type not in {"manual", "ban_subscription", "smart"}:
            watch_type = "manual"
        if not isinstance(source_player, str):
            source_player = ""
        if isinstance(risk_score, bool) or not isinstance(risk_score, int):
            risk_score = 0
        if not isinstance(risk_label, str):
            risk_label = ""
        if not isinstance(risk_reasons, list):
            risk_reasons = []
        clean_risk_reasons = [str(reason)[:160] for reason in risk_reasons if str(reason).strip()][:3]

        clean_notified_statuses = []
        for status in notified_statuses:
            status_model = PubgBanStatus.from_value(status if isinstance(status, str) else None)
            if status_model is not None and status_model.should_notify:
                clean_notified_statuses.append(status_model.value)
        normalized_last_status = last_status.strip().lower() if isinstance(last_status, str) else ""
        last_status_model = PubgBanStatus.from_value(normalized_last_status)
        if notified is True and not clean_notified_statuses and last_status_model is not None and last_status_model.should_notify:
            clean_notified_statuses.append(last_status_model.value)

        if not isinstance(created_at, str) or parse_iso_datetime(created_at) is None:
            created_at = datetime_to_iso(utc_now())

        if not isinstance(expires_at, str) or parse_iso_datetime(expires_at) is None:
            created = parse_iso_datetime(created_at) or utc_now()
            expires_at = datetime_to_iso(created + dt.timedelta(days=PUBG_WATCH_DURATION_DAYS))

        return cls(
            player=player_validation.value or "",
            platform=platform,
            notified=notified if isinstance(notified, bool) else False,
            notified_statuses=clean_notified_statuses,
            last_status=last_status if isinstance(last_status, str) else "",
            last_checked=last_checked if isinstance(last_checked, str) else "",
            created_at=created_at,
            expires_at=expires_at,
            watch_type=watch_type,
            source_player=source_player.strip()[:64],
            risk_score=max(0, min(risk_score, 100)),
            risk_label=risk_label.strip()[:32],
            risk_reasons=clean_risk_reasons,
        )

    @classmethod
    def create(
        cls,
        player: str,
        platform: str,
        status: str | None,
        *,
        watch_type: str = "manual",
        duration_days: int = PUBG_WATCH_DURATION_DAYS,
        source_player: str = "",
        risk_score: int = 0,
        risk_label: str = "",
        risk_reasons: list[str] | None = None,
    ) -> "PubgWatchItem":
        player_validation = validate_player_name(player)
        if not player_validation.is_valid:
            raise ValueError(player_validation.error or "invalid player name")

        created_at, expires_at = build_watch_timestamps(duration_days)
        status_model = PubgBanStatus.from_value(status)
        should_notify = status_model.should_notify if status_model is not None else False
        return cls(
            player=player_validation.value or "",
            platform=platform,
            notified=should_notify,
            notified_statuses=[status_model.value] if status_model is not None and should_notify else [],
            last_status=status or "",
            last_checked=created_at,
            created_at=created_at,
            expires_at=expires_at,
            watch_type=watch_type,
            source_player=source_player.strip()[:64],
            risk_score=max(0, min(risk_score, 100)),
            risk_label=risk_label.strip()[:32],
            risk_reasons=[str(reason)[:160] for reason in (risk_reasons or []) if str(reason).strip()][:3],
        )

    def to_state(self) -> PubgWatchState:
        state: PubgWatchState = {
            "player": self.player,
            "platform": self.platform,
            "notified": self.notified,
            "notified_statuses": list(self.notified_statuses or []),
            "last_status": self.last_status,
            "last_checked": self.last_checked,
            "created_at": self.created_at,
            "expires_at": self.expires_at,
        }
        if self.watch_type != "manual":
            state["watch_type"] = self.watch_type
        if self.source_player:
            state["source_player"] = self.source_player
        if self.risk_score:
            state["risk_score"] = self.risk_score
        if self.risk_label:
            state["risk_label"] = self.risk_label
        if self.risk_reasons:
            state["risk_reasons"] = list(self.risk_reasons)
        return state


class PubgRecentKiller(TypedDict):
    name: str
    match_count: int
    weapon: str
    map_name: str
    created_at: str


class PubgMatchResource(TypedDict):
    match_payload: dict[str, Any]
    telemetry_events: list[Any]


@dataclass(slots=True)
class PubgHttpResponse:
    status: int
    headers: Any
    data: Any = None
    text: str | None = None


def utc_now() -> dt.datetime:
    return dt.datetime.now(dt.UTC).replace(microsecond=0)


def datetime_to_iso(value: dt.datetime) -> str:
    return value.astimezone(dt.UTC).replace(microsecond=0).isoformat()


def parse_iso_datetime(value: object) -> dt.datetime | None:
    if not isinstance(value, str):
        return None

    try:
        parsed = dt.datetime.fromisoformat(value)
    except ValueError:
        return None

    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=dt.UTC)

    return parsed.astimezone(dt.UTC)


def format_discord_timestamp(value: str, style: str = "f") -> str:
    parsed = parse_iso_datetime(value)
    if parsed is None:
        return "`неизвестно`"

    return f"<t:{int(parsed.timestamp())}:{style}>"


def build_watch_timestamps(duration_days: int = PUBG_WATCH_DURATION_DAYS) -> tuple[str, str]:
    created = utc_now()
    expires = created + dt.timedelta(days=duration_days)
    return datetime_to_iso(created), datetime_to_iso(expires)


def normalize_watch_item(item: object) -> PubgWatchState | None:
    watch_item = PubgWatchItem.from_raw(item)
    return watch_item.to_state() if watch_item is not None else None
