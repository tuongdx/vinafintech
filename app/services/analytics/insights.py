"""Truy vấn số liệu cho Dashboard Analytics.

Tất cả phép tính dùng SQL aggregate (COUNT/SUM/AVG/GROUP BY) — không nạp bảng
thô vào bộ nhớ, không N+1.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date, datetime, timedelta

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models_analytics import (
    AnalyticsDailyStat,
    AnalyticsDeviceStat,
    AnalyticsEvent,
    AnalyticsEventRegistry,
    AnalyticsFeatureStat,
    AnalyticsPageView,
    AnalyticsSession,
    AnalyticsSourceStat,
    AnalyticsVisitor,
)
from app.services.analytics.aggregation import identity_expr
from app.services.analytics.timeutil import iter_days, local_today, range_bounds_utc, to_local

MAX_RANGE_DAYS = 366


@dataclass
class DateRange:
    start: date
    end: date
    preset: str

    @property
    def days(self) -> int:
        return (self.end - self.start).days + 1

    def bounds(self) -> tuple[datetime, datetime]:
        return range_bounds_utc(self.start, self.end)


def resolve_range(preset: str | None, date_from: str | None, date_to: str | None) -> DateRange:
    today = local_today()
    preset = (preset or "last_7_days").strip().lower()
    if preset == "today":
        return DateRange(today, today, preset)
    if preset == "yesterday":
        day = today - timedelta(days=1)
        return DateRange(day, day, preset)
    if preset == "last_30_days":
        return DateRange(today - timedelta(days=29), today, preset)
    if preset == "last_90_days":
        return DateRange(today - timedelta(days=89), today, preset)
    if preset == "this_month":
        return DateRange(today.replace(day=1), today, preset)
    if preset == "last_month":
        first = today.replace(day=1)
        last = first - timedelta(days=1)
        return DateRange(last.replace(day=1), last, preset)
    if preset == "custom" and date_from and date_to:
        start = _parse_day(date_from) or today
        end = _parse_day(date_to) or today
        if end < start:
            start, end = end, start
        start = max(start, end - timedelta(days=MAX_RANGE_DAYS - 1))
        return DateRange(start, min(end, today), "custom")
    # Mặc định + preset last_7_days
    return DateRange(today - timedelta(days=6), today, "last_7_days")


def _parse_day(raw: str) -> date | None:
    try:
        return date.fromisoformat(str(raw).strip())
    except (TypeError, ValueError):
        return None


def _identity_count(db: Session, model, start: datetime, end: datetime) -> int:
    return (
        db.query(func.count(func.distinct(identity_expr(AnalyticsVisitor.user_id, model.visitor_id))))
        .select_from(model)
        .join(AnalyticsVisitor, AnalyticsVisitor.id == model.visitor_id)
        .filter(model.is_excluded.is_(False), model.created_at >= start, model.created_at < end)
        .scalar()
        or 0
    )


def _pct(part: float, total: float) -> float:
    return round((part / total) * 100, 1) if total else 0.0


def _avg(value) -> float:
    return round(float(value or 0), 1)


# ============================================================
# OVERVIEW
# ============================================================
def overview(db: Session, rng: DateRange, cfg=None) -> dict:
    start, end = rng.bounds()
    min_pageviews = getattr(cfg, "engaged_min_pageviews", 2)
    min_seconds = getattr(cfg, "engaged_min_seconds", 10)
    pv = (AnalyticsPageView.is_excluded.is_(False), AnalyticsPageView.created_at >= start, AnalyticsPageView.created_at < end)
    ev = (AnalyticsEvent.is_excluded.is_(False), AnalyticsEvent.created_at >= start, AnalyticsEvent.created_at < end)
    se = (AnalyticsSession.is_excluded.is_(False), AnalyticsSession.started_at >= start, AnalyticsSession.started_at < end)

    page_views = db.query(func.count(AnalyticsPageView.id)).filter(*pv).scalar() or 0
    total_visitors = db.query(func.count(func.distinct(AnalyticsPageView.visitor_id))).filter(*pv).scalar() or 0
    unique_visitors = _identity_count(db, AnalyticsPageView, start, end)
    registered_users = (
        db.query(func.count(func.distinct(AnalyticsVisitor.user_id)))
        .select_from(AnalyticsPageView)
        .join(AnalyticsVisitor, AnalyticsVisitor.id == AnalyticsPageView.visitor_id)
        .filter(*pv, AnalyticsVisitor.user_id.isnot(None))
        .scalar()
        or 0
    )
    anonymous_visitors = (
        db.query(func.count(func.distinct(AnalyticsPageView.visitor_id)))
        .select_from(AnalyticsPageView)
        .join(AnalyticsVisitor, AnalyticsVisitor.id == AnalyticsPageView.visitor_id)
        .filter(*pv, AnalyticsVisitor.user_id.is_(None))
        .scalar()
        or 0
    )
    new_visitors = (
        db.query(func.count(func.distinct(AnalyticsPageView.visitor_id)))
        .join(AnalyticsVisitor, AnalyticsVisitor.id == AnalyticsPageView.visitor_id)
        .filter(*pv, AnalyticsVisitor.first_seen_at >= start, AnalyticsVisitor.first_seen_at < end)
        .scalar()
        or 0
    )
    total_sessions = db.query(func.count(AnalyticsSession.id)).filter(*se).scalar() or 0
    total_events = db.query(func.count(AnalyticsEvent.id)).filter(*ev).scalar() or 0
    avg_duration = db.query(func.avg(AnalyticsSession.duration_seconds)).filter(*se).scalar() or 0
    avg_engagement = db.query(func.avg(AnalyticsSession.engagement_duration_seconds)).filter(*se).scalar() or 0
    engaged_sessions = (
        db.query(func.count(AnalyticsSession.id))
        .filter(
            *se,
            (AnalyticsSession.page_view_count >= min_pageviews)
            | (AnalyticsSession.engagement_duration_seconds >= min_seconds),
        )
        .scalar()
        or 0
    )

    # DAU/WAU/MAU "tính đến" ngày cuối của khoảng đang chọn — distinct identity.
    def _active_days(days: int) -> int:
        d_end = rng.end
        d_start = d_end - timedelta(days=days - 1)
        a, b = range_bounds_utc(d_start, d_end)
        return _identity_count(db, AnalyticsPageView, a, b)

    return {
        "range": {"start": rng.start.isoformat(), "end": rng.end.isoformat(), "preset": rng.preset, "days": rng.days},
        "kpis": {
            "total_visitors": int(total_visitors),
            "unique_visitors": int(unique_visitors),
            "new_visitors": int(new_visitors),
            "returning_visitors": int(max(0, total_visitors - new_visitors)),
            "registered_users": int(registered_users),
            "anonymous_visitors": int(anonymous_visitors),
            "dau": _active_days(1),
            "wau": _active_days(7),
            "mau": _active_days(30),
            "total_sessions": int(total_sessions),
            "page_views": int(page_views),
            "total_events": int(total_events),
            "avg_session_duration_seconds": _avg(avg_duration),
            "avg_engagement_seconds": _avg(avg_engagement),
            "bounce_rate": _pct(total_sessions - engaged_sessions, total_sessions),
            "engaged_sessions": int(engaged_sessions),
            "pages_per_session": round(page_views / total_sessions, 2) if total_sessions else 0.0,
            "sessions_per_user": round(total_sessions / unique_visitors, 2) if unique_visitors else 0.0,
        },
        "series": _daily_series(db, rng),
    }


def _daily_series(db: Session, rng: DateRange) -> list[dict]:
    start, end = rng.bounds()
    # Số liệu ngày đã tổng hợp (nhanh) — ngày hiện tại có thể chưa có, bổ sung từ raw.
    stored = {
        row.stat_date: row
        for row in db.query(AnalyticsDailyStat).filter(
            AnalyticsDailyStat.stat_date >= rng.start, AnalyticsDailyStat.stat_date <= rng.end
        )
    }
    pv = (
        AnalyticsPageView.is_excluded.is_(False),
        AnalyticsPageView.created_at >= start,
        AnalyticsPageView.created_at < end,
    )
    se = (
        AnalyticsSession.is_excluded.is_(False),
        AnalyticsSession.started_at >= start,
        AnalyticsSession.started_at < end,
    )

    from app.services.analytics.timeutil import day_label_expr  # import cục bộ tránh vòng lặp

    pv_label = day_label_expr(db, AnalyticsPageView.created_at)
    se_label = day_label_expr(db, AnalyticsSession.started_at)
    visitor_rows = dict(
        db.query(pv_label, func.count(func.distinct(AnalyticsPageView.visitor_id))).filter(*pv).group_by(pv_label).all()
    )
    pv_rows = dict(db.query(pv_label, func.count(AnalyticsPageView.id)).filter(*pv).group_by(pv_label).all())
    session_rows = dict(db.query(se_label, func.count(AnalyticsSession.id)).filter(*se).group_by(se_label).all())
    new_rows = dict(
        db.query(pv_label, func.count(func.distinct(AnalyticsPageView.visitor_id)))
        .join(AnalyticsVisitor, AnalyticsVisitor.id == AnalyticsPageView.visitor_id)
        .filter(*pv)
        .group_by(pv_label)
        .all()
    )

    series = []
    for day in iter_days(rng.start, rng.end):
        key = day.isoformat()
        row = stored.get(day)
        total_visitors = int(visitor_rows.get(key, row.total_visitors if row else 0) or 0)
        new_visitors = int(new_rows.get(key, row.new_visitors if row else 0) or 0)
        series.append(
            {
                "date": key,
                "visitors": total_visitors,
                "page_views": int(pv_rows.get(key, row.page_views if row else 0) or 0),
                "sessions": int(session_rows.get(key, row.total_sessions if row else 0) or 0),
                "new_visitors": new_visitors,
                "returning_visitors": max(0, total_visitors - new_visitors),
            }
        )
    return series


# ============================================================
# USERS
# ============================================================
def users_analytics(db: Session, rng: DateRange, cfg=None) -> dict:
    data = overview(db, rng, cfg)
    kpis = data["kpis"]
    prev_start = rng.start - timedelta(days=rng.days)
    prev_end = rng.end - timedelta(days=rng.days)
    prev_unique = _identity_count(db, AnalyticsPageView, *range_bounds_utc(prev_start, prev_end))
    growth = _pct(kpis["unique_visitors"] - prev_unique, prev_unique) if prev_unique else 0.0
    return {
        "range": data["range"],
        "kpis": {
            "new_visitors": kpis["new_visitors"],
            "returning_visitors": kpis["returning_visitors"],
            "anonymous_visitors": kpis["anonymous_visitors"],
            "registered_visitors": kpis["registered_users"],
            "dau": kpis["dau"],
            "wau": kpis["wau"],
            "mau": kpis["mau"],
            "unique_visitors": kpis["unique_visitors"],
            "user_growth_rate": growth,
        },
        "series": data["series"],
    }


# ============================================================
# PAGES
# ============================================================
def pages_analytics(db: Session, rng: DateRange, *, search: str = "", sort: str = "page_views",
                    page: int = 1, page_size: int = 25) -> dict:
    start, end = rng.bounds()
    page = max(1, page)
    page_size = max(1, min(100, page_size))
    filters = [
        AnalyticsPageView.is_excluded.is_(False),
        AnalyticsPageView.created_at >= start,
        AnalyticsPageView.created_at < end,
    ]
    if search:
        filters.append(AnalyticsPageView.page_path.like(f"%{search.strip()[:120]}%"))
    total = db.query(func.count(func.distinct(AnalyticsPageView.page_path))).filter(*filters).scalar() or 0
    base = (
        db.query(
            AnalyticsPageView.page_path.label("page_path"),
            func.max(AnalyticsPageView.page_title).label("page_title"),
            func.count(AnalyticsPageView.id).label("page_views"),
            func.count(func.distinct(AnalyticsPageView.visitor_id)).label("unique_visitors"),
            func.count(func.distinct(AnalyticsPageView.session_id)).label("sessions"),
            func.avg(AnalyticsPageView.engagement_seconds).label("avg_engagement"),
        )
        .filter(*filters)
    )
    order = {
        "unique_visitors": func.count(func.distinct(AnalyticsPageView.visitor_id)).desc(),
        "engagement": func.avg(AnalyticsPageView.engagement_seconds).desc(),
        "path": AnalyticsPageView.page_path.asc(),
    }.get(sort, func.count(AnalyticsPageView.id).desc())
    rows = base.group_by(AnalyticsPageView.page_path).order_by(order).offset((page - 1) * page_size).limit(page_size).all()

    se_window = (
        AnalyticsSession.is_excluded.is_(False),
        AnalyticsSession.started_at >= start,
        AnalyticsSession.started_at < end,
    )
    entry = dict(
        db.query(AnalyticsSession.landing_page, func.count(AnalyticsSession.id))
        .filter(*se_window)
        .group_by(AnalyticsSession.landing_page)
        .all()
    )
    exit_ = dict(
        db.query(AnalyticsSession.exit_page, func.count(AnalyticsSession.id))
        .filter(*se_window)
        .group_by(AnalyticsSession.exit_page)
        .all()
    )
    items = [
        {
            "page_path": row.page_path,
            "page_title": row.page_title or "",
            "page_views": int(row.page_views or 0),
            "unique_visitors": int(row.unique_visitors or 0),
            "sessions": int(row.sessions or 0),
            "avg_engagement_seconds": _avg(row.avg_engagement),
            "entry_count": int(entry.get(row.page_path, 0) or 0),
            "exit_count": int(exit_.get(row.page_path, 0) or 0),
        }
        for row in rows
    ]
    return {"range": _range_dict(rng), "items": items, "total": total, "page": page, "page_size": page_size}


# ============================================================
# FEATURES
# ============================================================
def features_analytics(db: Session, rng: DateRange, *, sort: str = "events") -> dict:
    start, end = rng.bounds()
    total_visitors = _identity_count(db, AnalyticsPageView, start, end)
    rows = (
        db.query(
            AnalyticsEvent.event_category,
            func.count(AnalyticsEvent.id),
            func.count(func.distinct(identity_expr(AnalyticsVisitor.user_id, AnalyticsEvent.visitor_id))),
            func.count(func.distinct(AnalyticsVisitor.user_id)),
            func.count(func.distinct(AnalyticsEvent.session_id)),
        )
        .select_from(AnalyticsEvent)
        .join(AnalyticsVisitor, AnalyticsVisitor.id == AnalyticsEvent.visitor_id)
        .filter(
            AnalyticsEvent.is_excluded.is_(False),
            AnalyticsEvent.created_at >= start,
            AnalyticsEvent.created_at < end,
        )
        .group_by(AnalyticsEvent.event_category)
        .all()
    )
    prev_start = rng.start - timedelta(days=rng.days)
    prev_end = rng.end - timedelta(days=rng.days)
    prev_bounds = range_bounds_utc(prev_start, prev_end)
    prev_rows = dict(
        db.query(
            AnalyticsEvent.event_category,
            func.count(func.distinct(identity_expr(AnalyticsVisitor.user_id, AnalyticsEvent.visitor_id))),
        )
        .select_from(AnalyticsEvent)
        .join(AnalyticsVisitor, AnalyticsVisitor.id == AnalyticsEvent.visitor_id)
        .filter(
            AnalyticsEvent.is_excluded.is_(False),
            AnalyticsEvent.created_at >= prev_bounds[0],
            AnalyticsEvent.created_at < prev_bounds[1],
        )
        .group_by(AnalyticsEvent.event_category)
        .all()
    )
    items = []
    for category, events, visitors, users, sessions in rows:
        prev_visitors = int(prev_rows.get(category, 0) or 0)
        growth = _pct((visitors or 0) - prev_visitors, prev_visitors) if prev_visitors else 0.0
        items.append(
            {
                "feature_name": category or "other",
                "total_events": int(events or 0),
                "unique_visitors": int(visitors or 0),
                "unique_users": int(users or 0),
                "total_sessions": int(sessions or 0),
                # Mẫu số = tổng visitor (định danh đã hợp nhất) phát sinh page view trong cùng kỳ.
                "adoption_rate": _pct(visitors or 0, total_visitors),
                "growth_rate": growth,
            }
        )
    key = {
        "visitors": lambda x: x["unique_visitors"],
        "growth": lambda x: x["growth_rate"],
        "least": lambda x: x["total_events"],
    }.get(sort, lambda x: x["total_events"])
    items.sort(key=key, reverse=(sort != "least"))
    return {
        "range": _range_dict(rng),
        "items": items,
        "denominator_visitors": total_visitors,
        "denominator_note": "Adoption Rate = visitor dùng tính năng / tổng visitor có page view trong cùng kỳ.",
    }


# ============================================================
# EVENTS
# ============================================================
def events_analytics(db: Session, rng: DateRange, *, event_name: str = "", category: str = "",
                     page: int = 1, page_size: int = 25) -> dict:
    start, end = rng.bounds()
    page = max(1, page)
    page_size = max(1, min(100, page_size))
    filters = [
        AnalyticsEvent.is_excluded.is_(False),
        AnalyticsEvent.created_at >= start,
        AnalyticsEvent.created_at < end,
    ]
    if event_name:
        filters.append(AnalyticsEvent.event_name.like(f"%{event_name.strip()[:80]}%"))
    if category:
        filters.append(AnalyticsEvent.event_category == category)
    total = db.query(func.count(func.distinct(AnalyticsEvent.event_name))).filter(*filters).scalar() or 0
    q = (
        db.query(
            AnalyticsEvent.event_name,
            AnalyticsEvent.event_category,
            func.count(AnalyticsEvent.id).label("total_count"),
            func.count(func.distinct(AnalyticsEvent.visitor_id)).label("visitors"),
            func.count(func.distinct(AnalyticsEvent.user_id)).label("users"),
            func.max(AnalyticsEvent.created_at).label("last_triggered"),
        )
        .filter(*filters)
    )
    rows = (
        q.group_by(AnalyticsEvent.event_name, AnalyticsEvent.event_category)
        .order_by(func.count(AnalyticsEvent.id).desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
        .all()
    )
    names = [row.event_name for row in rows]
    sample: dict[str, str] = {}
    if names:
        latest = (
            db.query(AnalyticsEvent.event_name, func.max(AnalyticsEvent.id))
            .filter(
                AnalyticsEvent.event_name.in_(names),
                AnalyticsEvent.is_excluded.is_(False),
                AnalyticsEvent.created_at >= start,
                AnalyticsEvent.created_at < end,
            )
            .group_by(AnalyticsEvent.event_name)
            .all()
        )
        ids = [event_id for _name, event_id in latest]
        for row in db.query(AnalyticsEvent).filter(AnalyticsEvent.id.in_(ids)).all():
            sample[row.event_name] = row.properties or "{}"
    items = [
        {
            "event_name": row.event_name,
            "event_category": row.event_category,
            "total_count": int(row.total_count or 0),
            "unique_visitors": int(row.visitors or 0),
            "unique_users": int(row.users or 0),
            "last_triggered": to_local(row.last_triggered).strftime("%Y-%m-%d %H:%M") if row.last_triggered else "",
            "properties_sample": sample.get(row.event_name, "{}"),
        }
        for row in rows
    ]
    return {"range": _range_dict(rng), "items": items, "total": total, "page": page, "page_size": page_size}


def event_categories(db: Session) -> list[str]:
    return [row[0] for row in db.query(AnalyticsEventRegistry.event_category).distinct().order_by(AnalyticsEventRegistry.event_category).all()]


# ============================================================
# TRAFFIC SOURCES
# ============================================================
def sources_analytics(db: Session, rng: DateRange) -> dict:
    start, end = rng.bounds()
    pv = (
        AnalyticsPageView.is_excluded.is_(False),
        AnalyticsPageView.created_at >= start,
        AnalyticsPageView.created_at < end,
    )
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
    new_map = dict(
        db.query(AnalyticsPageView.traffic_source, func.count(func.distinct(AnalyticsPageView.visitor_id)))
        .join(AnalyticsVisitor, AnalyticsVisitor.id == AnalyticsPageView.visitor_id)
        .filter(*pv, AnalyticsVisitor.first_seen_at >= start, AnalyticsVisitor.first_seen_at < end)
        .group_by(AnalyticsPageView.traffic_source)
        .all()
    )
    total_visitors = sum(int(row[1] or 0) for row in rows)
    items = [
        {
            "source": row[0] or "direct",
            "visitors": int(row[1] or 0),
            "new_visitors": int(new_map.get(row[0], 0) or 0),
            "sessions": int(row[2] or 0),
            "page_views": int(row[3] or 0),
            "share": _pct(row[1] or 0, total_visitors),
        }
        for row in rows
    ]
    items.sort(key=lambda x: x["visitors"], reverse=True)
    domains = [
        {"domain": domain, "page_views": int(count or 0)}
        for domain, count in (
            db.query(AnalyticsPageView.referrer_domain, func.count(AnalyticsPageView.id))
            .filter(*pv, AnalyticsPageView.referrer_domain != "")
            .group_by(AnalyticsPageView.referrer_domain)
            .order_by(func.count(AnalyticsPageView.id).desc())
            .limit(10)
            .all()
        )
    ]
    return {"range": _range_dict(rng), "items": items, "top_referrers": domains}


# ============================================================
# DEVICES
# ============================================================
def devices_analytics(db: Session, rng: DateRange) -> dict:
    start, end = rng.bounds()
    pv = (
        AnalyticsPageView.is_excluded.is_(False),
        AnalyticsPageView.created_at >= start,
        AnalyticsPageView.created_at < end,
    )

    def _shape(rows) -> list[dict]:
        total = sum(int(row[1] or 0) for row in rows)
        return sorted(
            [
                {
                    "label": row[0] or "Other",
                    "visitors": int(row[1] or 0),
                    "page_views": int(row[2] or 0),
                    "share": _pct(row[1] or 0, total),
                }
                for row in rows
            ],
            key=lambda x: x["visitors"],
            reverse=True,
        )

    device_rows = (
        db.query(
            AnalyticsPageView.device_type,
            func.count(func.distinct(AnalyticsPageView.visitor_id)),
            func.count(AnalyticsPageView.id),
        )
        .filter(*pv)
        .group_by(AnalyticsPageView.device_type)
        .all()
    )
    browser_rows = (
        db.query(
            AnalyticsPageView.browser,
            func.count(func.distinct(AnalyticsPageView.visitor_id)),
            func.count(AnalyticsPageView.id),
        )
        .filter(*pv)
        .group_by(AnalyticsPageView.browser)
        .all()
    )
    os_rows = (
        db.query(
            AnalyticsSession.operating_system,
            func.count(func.distinct(AnalyticsPageView.visitor_id)),
            func.count(AnalyticsPageView.id),
        )
        .join(AnalyticsPageView, AnalyticsPageView.session_id == AnalyticsSession.id)
        .filter(*pv)
        .group_by(AnalyticsSession.operating_system)
        .all()
    )
    return {
        "range": _range_dict(rng),
        "device_type": _shape(device_rows),
        "browser": _shape(browser_rows),
        "operating_system": _shape(os_rows),
    }


# ============================================================
# EXPORT
# ============================================================
def export_table(db: Session, kind: str, rng: DateRange) -> tuple[list[str], list[list]]:
    if kind == "overview":
        data = overview(db, rng)
        headers = ["date", "visitors", "page_views", "sessions", "new_visitors", "returning_visitors"]
        return headers, [[row[h] for h in headers] for row in data["series"]]
    if kind == "pages":
        data = pages_analytics(db, rng, page=1, page_size=100)
        headers = ["page_path", "page_title", "page_views", "unique_visitors", "sessions",
                   "avg_engagement_seconds", "entry_count", "exit_count"]
        return headers, [[row[h] for h in headers] for row in data["items"]]
    if kind == "features":
        data = features_analytics(db, rng)
        headers = ["feature_name", "total_events", "unique_visitors", "unique_users",
                   "total_sessions", "adoption_rate", "growth_rate"]
        return headers, [[row[h] for h in headers] for row in data["items"]]
    if kind == "events":
        data = events_analytics(db, rng, page=1, page_size=100)
        headers = ["event_name", "event_category", "total_count", "unique_visitors", "unique_users", "last_triggered"]
        return headers, [[row[h] for h in headers] for row in data["items"]]
    if kind == "sources":
        data = sources_analytics(db, rng)
        headers = ["source", "visitors", "new_visitors", "sessions", "page_views", "share"]
        return headers, [[row[h] for h in headers] for row in data["items"]]
    if kind == "devices":
        data = devices_analytics(db, rng)
        headers = ["label", "visitors", "page_views", "share"]
        return headers, [[row[h] for h in headers] for row in data["device_type"]]
    raise ValueError("Loại xuất dữ liệu không hợp lệ.")


def storage_status(db: Session) -> dict:
    """Trạng thái nhanh của kho dữ liệu Analytics (dùng cho màn hình Settings)."""
    return {
        "visitors": db.query(func.count(AnalyticsVisitor.id)).scalar() or 0,
        "sessions": db.query(func.count(AnalyticsSession.id)).scalar() or 0,
        "page_views": db.query(func.count(AnalyticsPageView.id)).scalar() or 0,
        "events": db.query(func.count(AnalyticsEvent.id)).scalar() or 0,
        "daily_stats": db.query(func.count(AnalyticsDailyStat.id)).scalar() or 0,
        "feature_stats": db.query(func.count(AnalyticsFeatureStat.id)).scalar() or 0,
        "source_stats": db.query(func.count(AnalyticsSourceStat.id)).scalar() or 0,
        "device_stats": db.query(func.count(AnalyticsDeviceStat.id)).scalar() or 0,
    }


def _range_dict(rng: DateRange) -> dict:
    return {"start": rng.start.isoformat(), "end": rng.end.isoformat(), "preset": rng.preset, "days": rng.days}


def local_now_label(naive_utc: datetime) -> str:
    return to_local(naive_utc).strftime("%Y-%m-%d %H:%M")
