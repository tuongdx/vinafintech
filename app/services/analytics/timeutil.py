"""Tiện ích thời gian cho Analytics (Asia/Ho_Chi_Minh, lưu UTC naive)."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from zoneinfo import ZoneInfo

from sqlalchemy import func, text
from sqlalchemy.orm import Session

from app.core.config import settings


def tz() -> ZoneInfo:
    try:
        return ZoneInfo(settings.analytics_timezone)
    except Exception:  # noqa: BLE001 — timezone sai trong cấu hình → fallback VN
        return ZoneInfo("Asia/Ho_Chi_Minh")


def local_today() -> date:
    return datetime.now(tz()).date()


def to_local(naive_utc: datetime) -> datetime:
    return naive_utc.replace(tzinfo=timezone.utc).astimezone(tz())


def day_bounds_utc(day: date) -> tuple[datetime, datetime]:
    """[start, end) tính bằng UTC naive cho một ngày theo giờ VN."""
    zone = tz()
    start = datetime.combine(day, time.min, tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)
    end = datetime.combine(day + timedelta(days=1), time.min, tzinfo=zone).astimezone(timezone.utc).replace(tzinfo=None)
    return start, end


def range_bounds_utc(start_day: date, end_day: date) -> tuple[datetime, datetime]:
    start, _ = day_bounds_utc(start_day)
    _, end = day_bounds_utc(end_day)
    return start, end


def offset_hours(day: date | None = None) -> float:
    """Độ lệch múi giờ so với UTC (VN = +7). VN không có DST nên dùng hằng số theo ngày."""
    ref = datetime.combine(day or local_today(), time(12, 0), tzinfo=tz())
    return ref.utcoffset().total_seconds() / 3600 if ref.utcoffset() else 7.0


def day_label_expr(db: Session, column):
    """SQL trả về 'YYYY-MM-DD' theo giờ VN cho cột timestamp (UTC naive).

    Chỉ dùng cho SQLite/PostgreSQL — 2 dialect app đang hỗ trợ.
    """
    hours = int(offset_hours())
    dialect = db.get_bind().dialect.name
    if dialect == "sqlite":
        return func.strftime("%Y-%m-%d", column, f"{hours:+d} hours")
    # PostgreSQL: timestamp + interval '7 hours' rồi format ngày
    return func.to_char(column + text(f"interval '{hours} hours'"), "YYYY-MM-DD")


def iter_days(start_day: date, end_day: date):
    cursor = start_day
    while cursor <= end_day:
        yield cursor
        cursor += timedelta(days=1)
