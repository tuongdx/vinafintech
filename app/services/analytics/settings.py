"""Cấu hình module Analytics — lưu ở bảng ``settings`` (key ``analytics_*``).

Mặc định lấy từ ``app.core.config.settings`` nhưng Super Admin/Admin có thể đổi
trực tiếp trong màn hình "VinaFintech Analytics" mà không cần deploy lại.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import Setting

PREFIX = "analytics_"

# key -> (default, kiểu)
_DEFAULTS: dict[str, tuple[str, type]] = {
    "enabled": ("1" if settings.analytics_enabled else "0", bool),
    "exclude_admin": ("1", bool),
    "exclude_internal_ips": ("", str),
    "session_timeout_minutes": (str(settings.analytics_session_timeout_minutes), int),
    "retention_days": (str(settings.analytics_retention_days), int),
    "engaged_min_seconds": ("10", int),
    "engaged_min_pageviews": ("2", int),
    "event_tracking_enabled": ("1", bool),
    "bot_filter_enabled": ("1" if settings.analytics_bot_filter_enabled else "0", bool),
    "consent_required": ("0", bool),
    "last_aggregated_at": ("", str),
    "last_aggregated_date": ("", str),
}

_TIMEZONE = settings.analytics_timezone


def _truthy(value: str) -> bool:
    return str(value).strip().lower() in {"1", "true", "yes", "on"}


@dataclass
class AnalyticsConfig:
    enabled: bool
    exclude_admin: bool
    exclude_internal_ips: tuple[str, ...]
    session_timeout_minutes: int
    retention_days: int
    engaged_min_seconds: int
    engaged_min_pageviews: int
    event_tracking_enabled: bool
    bot_filter_enabled: bool
    consent_required: bool
    timezone: str = _TIMEZONE

    def as_dict(self) -> dict:
        data = {
            "enabled": self.enabled,
            "exclude_admin": self.exclude_admin,
            "exclude_internal_ips": ",".join(self.exclude_internal_ips),
            "session_timeout_minutes": self.session_timeout_minutes,
            "retention_days": self.retention_days,
            "engaged_min_seconds": self.engaged_min_seconds,
            "engaged_min_pageviews": self.engaged_min_pageviews,
            "event_tracking_enabled": self.event_tracking_enabled,
            "bot_filter_enabled": self.bot_filter_enabled,
            "consent_required": self.consent_required,
            "timezone": self.timezone,
        }
        return data


def load(db: Session) -> AnalyticsConfig:
    """Đọc toàn bộ cấu hình analytics (1 query duy nhất)."""
    rows = db.query(Setting).filter(Setting.key.like(f"{PREFIX}%")).all()
    raw = {row.key[len(PREFIX):]: (row.value or "") for row in rows}

    def value(key: str) -> str:
        default, _kind = _DEFAULTS[key]
        return raw.get(key, default)

    ips = tuple(ip.strip() for ip in value("exclude_internal_ips").split(",") if ip.strip())
    return AnalyticsConfig(
        enabled=_truthy(value("enabled")),
        exclude_admin=_truthy(value("exclude_admin")),
        exclude_internal_ips=ips,
        session_timeout_minutes=max(1, _coerce_int(value("session_timeout_minutes"), 30)),
        retention_days=max(1, _coerce_int(value("retention_days"), 365)),
        engaged_min_seconds=max(0, _coerce_int(value("engaged_min_seconds"), 10)),
        engaged_min_pageviews=max(1, _coerce_int(value("engaged_min_pageviews"), 2)),
        event_tracking_enabled=_truthy(value("event_tracking_enabled")),
        bot_filter_enabled=_truthy(value("bot_filter_enabled")),
        consent_required=_truthy(value("consent_required")),
    )


def _coerce_int(value: str, fallback: int) -> int:
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return fallback


_ALLOWED_STRING_KEYS = {"exclude_internal_ips"}


def update(db: Session, data: dict) -> AnalyticsConfig:
    """Cập nhật cấu hình. Chỉ nhận key thuộc whitelist + validate kiểu."""
    for key, raw_value in data.items():
        if key not in _DEFAULTS or key.startswith("last_aggregated"):
            continue
        _default, kind = _DEFAULTS[key]
        if kind is bool:
            clean = "1" if _truthy(str(raw_value)) else "0"
        elif kind is int:
            clean = str(max(0, _coerce_int(str(raw_value), 0)))
        else:
            if key == "exclude_internal_ips":
                parts = [p.strip() for p in str(raw_value or "").split(",") if p.strip()]
                clean = ",".join(parts[:50])[:1000]
            else:
                clean = str(raw_value or "")[:1000]
        _upsert(db, key, clean)
    db.commit()
    return load(db)


def set_status(db: Session, *, aggregated_at: datetime, last_date: str) -> None:
    _upsert(db, "last_aggregated_at", aggregated_at.strftime("%Y-%m-%dT%H:%M:%SZ"))
    _upsert(db, "last_aggregated_date", last_date)
    db.commit()


def get_status(db: Session) -> dict:
    rows = db.query(Setting).filter(Setting.key.in_([f"{PREFIX}last_aggregated_at", f"{PREFIX}last_aggregated_date"])).all()
    data = {row.key[len(PREFIX):]: row.value for row in rows}
    return {
        "last_aggregated_at": data.get("last_aggregated_at", ""),
        "last_aggregated_date": data.get("last_aggregated_date", ""),
    }


def _upsert(db: Session, key: str, value: str) -> None:
    full_key = f"{PREFIX}{key}"
    row = db.query(Setting).filter(Setting.key == full_key).first()
    if row is None:
        db.add(Setting(key=full_key, value=value))
    else:
        row.value = value
