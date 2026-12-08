"""Tổng hợp dữ liệu Analytics theo ngày (idempotent, chạy lại không cộng trùng).

Mỗi lần chạy sẽ UPSERT theo ``stat_date`` (và theo feature/source/device), nên có
thể chạy lại bất kỳ lúc nào — kể cả để cập nhật số liệu của ngày hiện tại hoặc
nhận dữ liệu đến muộn.
"""
from __future__ import annotations

import logging
import threading
from datetime import date, datetime, timedelta

from sqlalchemy import String, case, cast, func, literal, or_
from sqlalchemy.orm import Session

from app.db import SessionLocal
from app.models_analytics import (
    AnalyticsDailyStat,
    AnalyticsDeviceStat,
    AnalyticsEvent,
    AnalyticsFeatureStat,
    AnalyticsPageView,
    AnalyticsSession,
    AnalyticsSourceStat,
    AnalyticsVisitor,
)
from app.services.analytics import settings as analytics_settings
from app.services.analytics.settings import AnalyticsConfig
from app.services.analytics.timeutil import day_bounds_utc, iter_days, local_today

logger = logging.getLogger("vinafintech.analytics")


def identity_expr(visitor_user_id_column, visitor_id_column):
    """Định danh đã hợp nhất: visitor đã đăng nhập → 'u:<id>', khách → 'v:<visitor_id>'.

    ``visitor_user_id_column`` phải là ``analytics_visitors.user_id`` (kèm JOIN) để
    lịch sử ẩn danh của cùng visitor được hợp nhất sau khi đăng nhập — không đếm trùng.
    """
    return case(
        (visitor_user_id_column.isnot(None), literal("u:") + cast(visitor_user_id_column, String)),
        else_=literal("v:") + cast(visitor_id_column, String),
    )


def _upsert(db: Session, model, keys: dict, values: dict):
    row = db.query(model).filter_by(**keys).first()
    if row is None:
        row = model(**keys, **values)
        db.add(row)
    else:
        for key, value in values.items():
            setattr(row, key, value)
    return row


def close_stale_sessions(db: Session, cfg: AnalyticsConfig, now: datetime | None = None) -> int:
    """Đóng các session quá ``session_timeout_minutes`` không hoạt động (idempotent)."""
    now = now or datetime.utcnow()
    cutoff = now - timedelta(minutes=cfg.session_timeout_minutes)
    engaged = or_(
        AnalyticsSession.page_view_count >= cfg.engaged_min_pageviews,
        AnalyticsSession.engagement_duration_seconds >= cfg.engaged_min_seconds,
    )
    return (
        db.query(AnalyticsSession)
        .filter(AnalyticsSession.ended_at.is_(None), AnalyticsSession.last_activity_at < cutoff)
        .update(
            {
                AnalyticsSession.ended_at: AnalyticsSession.last_activity_at,
                AnalyticsSession.is_bounce: case((engaged, False), else_=True),
            },
            synchronize_session=False,
        )
    )


def aggregate_day(db: Session, day: date, cfg: AnalyticsConfig) -> AnalyticsDailyStat:
    start, end = day_bounds_utc(day)
    pv_window = (AnalyticsPageView.is_excluded.is_(False), AnalyticsPageView.created_at >= start, AnalyticsPageView.created_at < end)
    ev_window = (AnalyticsEvent.is_excluded.is_(False), AnalyticsEvent.created_at >= start, AnalyticsEvent.created_at < end)
    se_window = (AnalyticsSession.is_excluded.is_(False), AnalyticsSession.started_at >= start, AnalyticsSession.started_at < end)

    page_views = db.query(func.count(AnalyticsPageView.id)).filter(*pv_window).scalar() or 0
    total_visitors = db.query(func.count(func.distinct(AnalyticsPageView.visitor_id))).filter(*pv_window).scalar() or 0
    unique_visitors = (
        db.query(func.count(func.distinct(identity_expr(AnalyticsVisitor.user_id, AnalyticsPageView.visitor_id))))
        .select_from(AnalyticsPageView)
        .join(AnalyticsVisitor, AnalyticsVisitor.id == AnalyticsPageView.visitor_id)
        .filter(*pv_window)
        .scalar()
        or 0
    )
    registered_users = (
        db.query(func.count(func.distinct(AnalyticsVisitor.user_id)))
        .select_from(AnalyticsPageView)
        .join(AnalyticsVisitor, AnalyticsVisitor.id == AnalyticsPageView.visitor_id)
        .filter(*pv_window, AnalyticsVisitor.user_id.isnot(None))
        .scalar()
        or 0
    )
    anonymous_visitors = (
        db.query(func.count(func.distinct(AnalyticsPageView.visitor_id)))
        .select_from(AnalyticsPageView)
        .join(AnalyticsVisitor, AnalyticsVisitor.id == AnalyticsPageView.visitor_id)
        .filter(*pv_window, AnalyticsVisitor.user_id.is_(None))
        .scalar()
        or 0
    )
    new_visitors = (
        db.query(func.count(func.distinct(AnalyticsPageView.visitor_id)))
        .join(AnalyticsVisitor, AnalyticsVisitor.id == AnalyticsPageView.visitor_id)
        .filter(*pv_window, AnalyticsVisitor.first_seen_at >= start, AnalyticsVisitor.first_seen_at < end)
        .scalar()
        or 0
    )

    total_sessions = db.query(func.count(AnalyticsSession.id)).filter(*se_window).scalar() or 0
    engagement_sum = db.query(func.coalesce(func.sum(AnalyticsSession.engagement_duration_seconds), 0)).filter(*se_window).scalar() or 0
    engaged_expr = or_(
        AnalyticsSession.page_view_count >= cfg.engaged_min_pageviews,
        AnalyticsSession.engagement_duration_seconds >= cfg.engaged_min_seconds,
    )
    engaged_sessions = db.query(func.count(AnalyticsSession.id)).filter(*se_window, engaged_expr).scalar() or 0

    total_events = db.query(func.count(AnalyticsEvent.id)).filter(*ev_window).scalar() or 0

    stat = _upsert(
        db,
        AnalyticsDailyStat,
        {"stat_date": day},
        {
            "total_visitors": int(total_visitors),
            "unique_visitors": int(unique_visitors),
            "new_visitors": int(new_visitors),
            "returning_visitors": int(max(0, total_visitors - new_visitors)),
            "registered_users": int(registered_users),
            "anonymous_visitors": int(anonymous_visitors),
            "total_sessions": int(total_sessions),
            "page_views": int(page_views),
            "total_events": int(total_events),
            "engaged_sessions": int(engaged_sessions),
            "bounce_sessions": int(max(0, total_sessions - engaged_sessions)),
            "engagement_duration_seconds": int(engagement_sum),
            "updated_at": datetime.utcnow(),
        },
    )
    _aggregate_features(db, day, pv_window, ev_window)
    _aggregate_sources(db, day, start, end)
    _aggregate_devices(db, day, pv_window)
    return stat


def _aggregate_features(db: Session, day: date, pv_window, ev_window) -> None:
    rows = (
        db.query(
            AnalyticsEvent.event_category,
            func.count(func.distinct(identity_expr(AnalyticsVisitor.user_id, AnalyticsEvent.visitor_id))),
            func.count(func.distinct(AnalyticsVisitor.user_id)),
            func.count(AnalyticsEvent.id),
            func.count(func.distinct(AnalyticsEvent.session_id)),
        )
        .select_from(AnalyticsEvent)
        .join(AnalyticsVisitor, AnalyticsVisitor.id == AnalyticsEvent.visitor_id)
        .filter(*ev_window)
        .group_by(AnalyticsEvent.event_category)
        .all()
    )
    seen = set()
    for category, visitors, users, events, sessions in rows:
        name = category or "other"
        seen.add(name)
        _upsert(
            db,
            AnalyticsFeatureStat,
            {"stat_date": day, "feature_name": name},
            {
                "unique_visitors": int(visitors or 0),
                "unique_users": int(users or 0),
                "total_events": int(events or 0),
                "total_sessions": int(sessions or 0),
            },
        )
    # Ngày không còn event của feature nào → cập nhật về 0 thay vì giữ số cũ.
    for row in db.query(AnalyticsFeatureStat).filter(AnalyticsFeatureStat.stat_date == day).all():
        if row.feature_name not in seen:
            row.unique_visitors = row.unique_users = row.total_events = row.total_sessions = 0


def _aggregate_sources(db: Session, day: date, start: datetime, end: datetime) -> None:
    pv = (AnalyticsPageView.is_excluded.is_(False), AnalyticsPageView.created_at >= start, AnalyticsPageView.created_at < end)
    rows = (
        db.query(
            AnalyticsPageView.traffic_source,
            func.count(func.distinct(AnalyticsPageView.visitor_id)),
            func.count(func.distinct(AnalyticsPageView.session_id)),
            func.count(AnalyticsPageView.id),
        )
        .filter(*pv)
        .group_by(AnalyticsPageView.traffic_source)
        .all()
    )
    new_rows = (
        db.query(AnalyticsPageView.traffic_source, func.count(func.distinct(AnalyticsPageView.visitor_id)))
        .join(AnalyticsVisitor, AnalyticsVisitor.id == AnalyticsPageView.visitor_id)
        .filter(*pv, AnalyticsVisitor.first_seen_at >= start, AnalyticsVisitor.first_seen_at < end)
        .group_by(AnalyticsPageView.traffic_source)
        .all()
    )
    new_map = {source or "direct": int(count or 0) for source, count in new_rows}
    seen = set()
    for source, visitors, sessions, page_views in rows:
        name = source or "direct"
        seen.add(name)
        _upsert(
            db,
            AnalyticsSourceStat,
            {"stat_date": day, "source": name},
            {
                "visitors": int(visitors or 0),
                "new_visitors": new_map.get(name, 0),
                "sessions": int(sessions or 0),
                "page_views": int(page_views or 0),
            },
        )
    for row in db.query(AnalyticsSourceStat).filter(AnalyticsSourceStat.stat_date == day).all():
        if row.source not in seen:
            row.visitors = row.new_visitors = row.sessions = row.page_views = 0


def _aggregate_devices(db: Session, day: date, pv_window) -> None:
    dimensions = [
        ("device_type", AnalyticsPageView.device_type),
        ("browser", AnalyticsPageView.browser),
        ("operating_system", AnalyticsSession.operating_system),
    ]
    for dimension, column in dimensions:
        query = db.query(
            column,
            func.count(func.distinct(AnalyticsPageView.visitor_id)),
            func.count(func.distinct(AnalyticsPageView.session_id)),
        ).filter(*pv_window)
        if column is AnalyticsSession.operating_system:
            query = query.join(AnalyticsSession, AnalyticsSession.id == AnalyticsPageView.session_id)
        rows = query.group_by(column).all()
        merged: dict[str, list[int]] = {}
        for value, visitors, sessions in rows:
            key = (value or "Other")[:60]
            bucket = merged.setdefault(key, [0, 0])
            bucket[0] += int(visitors or 0)
            bucket[1] += int(sessions or 0)
        seen = set()
        for key, (visitors, sessions) in merged.items():
            seen.add(key)
            _upsert(
                db,
                AnalyticsDeviceStat,
                {"stat_date": day, "dimension": dimension, "value": key},
                {"visitors": visitors, "sessions": sessions},
            )
        for row in db.query(AnalyticsDeviceStat).filter(
            AnalyticsDeviceStat.stat_date == day, AnalyticsDeviceStat.dimension == dimension
        ).all():
            if row.value not in seen:
                row.visitors = row.sessions = 0


def aggregate_range(db: Session, start_day: date, end_day: date, cfg: AnalyticsConfig) -> list[AnalyticsDailyStat]:
    stats = []
    for day in iter_days(start_day, end_day):
        stats.append(aggregate_day(db, day, cfg))
    db.commit()
    return stats


def purge_old_data(db: Session, cfg: AnalyticsConfig) -> int:
    """Xoá dữ liệu thô vượt retention. Số liệu tổng hợp theo ngày được giữ lại."""
    cutoff = datetime.utcnow() - timedelta(days=cfg.retention_days)
    removed = db.query(AnalyticsPageView).filter(AnalyticsPageView.created_at < cutoff).delete(synchronize_session=False)
    removed += db.query(AnalyticsEvent).filter(AnalyticsEvent.created_at < cutoff).delete(synchronize_session=False)
    removed += db.query(AnalyticsSession).filter(AnalyticsSession.started_at < cutoff).delete(synchronize_session=False)
    removed += (
        db.query(AnalyticsVisitor)
        .filter(AnalyticsVisitor.last_seen_at < cutoff)
        .filter(~AnalyticsVisitor.id.in_(db.query(AnalyticsSession.visitor_id)))
        .delete(synchronize_session=False)
    )
    db.commit()
    return removed


def run_aggregation(db: Session, days_back: int = 2) -> dict:
    """Đóng session cũ + tổng hợp các ngày gần nhất + dọn retention.

    Chạy nền định kỳ (không chạy trong request của người dùng).
    """
    cfg = analytics_settings.load(db)
    close_stale_sessions(db, cfg)
    db.commit()
    today = local_today()
    start_day = today - timedelta(days=max(1, days_back))
    aggregate_range(db, start_day, today, cfg)
    purged = purge_old_data(db, cfg)
    aggregated_at = datetime.utcnow()
    analytics_settings.set_status(db, aggregated_at=aggregated_at, last_date=today.isoformat())
    return {
        "aggregated_from": start_day.isoformat(),
        "aggregated_to": today.isoformat(),
        "purged_rows": int(purged),
        "aggregated_at": aggregated_at.strftime("%Y-%m-%dT%H:%M:%SZ"),
    }


_scheduler_started = False


def start_scheduler(interval_minutes: int) -> None:
    """Thread nền nhẹ: tổng hợp định kỳ, không chặn startup và không chặn request."""
    global _scheduler_started
    if _scheduler_started:
        return
    _scheduler_started = True
    wait_seconds = max(60, int(interval_minutes) * 60)

    def _loop() -> None:
        # Chờ 60s sau boot để không tranh tài nguyên với health-check/warm cache.
        threading.Event().wait(60)
        while True:
            try:
                db = SessionLocal()
                try:
                    run_aggregation(db)
                finally:
                    db.close()
            except Exception as exc:  # noqa: BLE001 — không được làm chết process
                logger.warning("Analytics aggregation lỗi: %s", exc)
            threading.Event().wait(wait_seconds)

    threading.Thread(target=_loop, name="analytics-aggregator", daemon=True).start()
