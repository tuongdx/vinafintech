"""API VinaFintech Analytics.

Public tracking (khách chưa đăng nhập vẫn gửi được) + API Dashboard cho Admin.

- ``/api/analytics/*``        : tracking + consent + cấu hình SDK
- ``/api/admin/analytics/*``  : dashboard, settings, registry, export (chỉ admin)
"""
from __future__ import annotations

import csv
import io
from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.dependencies import get_optional_user, require_roles
from app.db import get_db
from app.models import RoleEnum, User
from app.models_analytics import AnalyticsEventRegistry
from app.services.analytics import aggregation, insights
from app.services.analytics import settings as analytics_settings
from app.services.analytics import tracking

router = APIRouter(prefix="/analytics", tags=["analytics"])
admin_router = APIRouter(prefix="/admin/analytics", tags=["admin-analytics"])

MAX_BODY_BYTES = 32 * 1024
MAX_BATCH_EVENTS = 20
_ADMIN_ROLES = (RoleEnum.super_admin, RoleEnum.admin)


# ============================================================
# Schemas
# ============================================================
class PageViewPayload(BaseModel):
    page_path: str | None = None
    page_title: str | None = None
    referrer: str | None = None
    utm_source: str | None = None
    utm_medium: str | None = None
    utm_campaign: str | None = None
    event_uuid: str | None = None
    heartbeat: bool = False
    engagement_seconds: int = Field(default=0, ge=0, le=tracking.MAX_ENGAGEMENT_STEP_SECONDS)


class EventPayload(PageViewPayload):
    event_name: str = Field(min_length=1, max_length=80)
    event_category: str | None = None
    properties: dict[str, Any] | None = None


class BatchPayload(BaseModel):
    events: list[dict[str, Any]] = Field(default_factory=list)


class ConsentPayload(BaseModel):
    status: str

    def validated(self) -> str:
        status = self.status.strip().lower()
        if status not in {"granted", "denied"}:
            raise HTTPException(status_code=400, detail="consent phải là 'granted' hoặc 'denied'.")
        return status


class SettingsPayload(BaseModel):
    enabled: bool | None = None
    exclude_admin: bool | None = None
    exclude_internal_ips: str | None = None
    session_timeout_minutes: int | None = None
    retention_days: int | None = None
    engaged_min_seconds: int | None = None
    engaged_min_pageviews: int | None = None
    event_tracking_enabled: bool | None = None
    bot_filter_enabled: bool | None = None
    consent_required: bool | None = None


class RegistryPayload(BaseModel):
    event_name: str = Field(min_length=2, max_length=64)
    event_category: str = "other"
    description: str = ""
    is_enabled: bool = True


# ============================================================
# Helpers
# ============================================================
def _rate_limit(request: Request) -> None:
    key = tracking.client_ip(request) or "unknown"
    if tracking.is_rate_limited(f"track:{key}", settings.analytics_rate_limit_per_min):
        raise HTTPException(status_code=429, detail="Quá nhiều request tracking. Vui lòng thử lại sau.")


def _reject_large_request(request: Request) -> None:
    try:
        length = int(request.headers.get("content-length") or 0)
    except ValueError:
        length = 0
    if length > MAX_BODY_BYTES:
        raise HTTPException(status_code=413, detail="Payload quá lớn.")


def _finish(response: Response, outcome: tracking.TrackOutcome) -> dict:
    tracking.apply_cookies(response, outcome)
    response.headers["Cache-Control"] = "no-store"
    return {
        "ok": True,
        "recorded": outcome.recorded,
        "reason": outcome.reason,
        "session_timeout_minutes": outcome.session_timeout_minutes,
    }


def _cfg(db: Session):
    return analytics_settings.load(db)


# ============================================================
# Public tracking API
# ============================================================
@router.get("/config")
def public_config(request: Request, response: Response, db: Session = Depends(get_db)):
    """Cấu hình nhẹ cho SDK + trạng thái consent hiện tại của trình duyệt."""
    response.headers["Cache-Control"] = "no-store"
    cfg = _cfg(db)
    consent = (request.cookies.get(tracking.COOKIE_CONSENT) or "unknown").lower()
    data = tracking.config_snapshot(db, cfg)
    data["consent_status"] = consent
    return data


@router.post("/consent")
def set_consent(payload: ConsentPayload, request: Request, response: Response, db: Session = Depends(get_db)):
    status = payload.validated()
    tracking.set_consent(db, request, status)
    secure = (request.headers.get("x-forwarded-proto") or request.url.scheme) == "https"
    response.set_cookie(
        tracking.COOKIE_CONSENT,
        status,
        max_age=60 * 60 * 24 * 365,
        httponly=False,  # SDK cần đọc để tự tắt tracking khi người dùng từ chối
        samesite="lax",
        secure=secure,
        path="/",
    )
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True, "status": status}


@router.post("/track/pageview", status_code=202)
def track_page_view(
    payload: PageViewPayload,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    user: User | None = Depends(get_optional_user),
):
    _reject_large_request(request)
    _rate_limit(request)
    outcome = tracking.record_page_view(db, request, user, payload.model_dump(), _cfg(db))
    return _finish(response, outcome)


@router.post("/track/event", status_code=202)
def track_event(
    payload: EventPayload,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    user: User | None = Depends(get_optional_user),
):
    _reject_large_request(request)
    _rate_limit(request)
    try:
        outcome = tracking.record_event(db, request, user, payload.model_dump(), _cfg(db))
    except tracking.EventRejected as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    return _finish(response, outcome)


@router.post("/track/batch", status_code=202)
def track_batch(
    payload: BatchPayload,
    request: Request,
    response: Response,
    db: Session = Depends(get_db),
    user: User | None = Depends(get_optional_user),
):
    """Gộp nhiều page view/event trong 1 request (SDK dùng sendBeacon)."""
    _reject_large_request(request)
    _rate_limit(request)
    cfg = _cfg(db)
    recorded = 0
    skipped = 0
    errors: list[str] = []
    cookies: tracking.TrackOutcome | None = None
    for item in payload.events[:MAX_BATCH_EVENTS]:
        if not isinstance(item, dict):
            skipped += 1
            continue
        kind = str(item.get("type") or "event").lower()
        try:
            if kind == "pageview":
                outcome = tracking.record_page_view(db, request, user, item, cfg)
            else:
                outcome = tracking.record_event(db, request, user, item, cfg)
        except tracking.EventRejected as exc:
            skipped += 1
            errors.append(str(exc))
            continue
        if outcome.recorded:
            recorded += 1
            cookies = outcome
        else:
            skipped += 1
    if cookies is not None:
        tracking.apply_cookies(response, cookies)
    response.headers["Cache-Control"] = "no-store"
    return {"ok": True, "recorded": recorded, "skipped": skipped, "errors": errors[:5]}


# ============================================================
# Admin API
# ============================================================
def _range(preset: str | None, date_from: str | None, date_to: str | None) -> insights.DateRange:
    return insights.resolve_range(preset, date_from, date_to)


@admin_router.get("/overview")
def admin_overview(
    preset: str | None = Query(default="last_7_days"),
    date_from: str | None = Query(default=None, alias="from"),
    date_to: str | None = Query(default=None, alias="to"),
    db: Session = Depends(get_db),
    _user: User = Depends(require_roles(*_ADMIN_ROLES)),
):
    return insights.overview(db, _range(preset, date_from, date_to), _cfg(db))


@admin_router.get("/users")
def admin_users(
    preset: str | None = Query(default="last_7_days"),
    date_from: str | None = Query(default=None, alias="from"),
    date_to: str | None = Query(default=None, alias="to"),
    db: Session = Depends(get_db),
    _user: User = Depends(require_roles(*_ADMIN_ROLES)),
):
    return insights.users_analytics(db, _range(preset, date_from, date_to), _cfg(db))


@admin_router.get("/pages")
def admin_pages(
    preset: str | None = Query(default="last_7_days"),
    date_from: str | None = Query(default=None, alias="from"),
    date_to: str | None = Query(default=None, alias="to"),
    q: str = Query(default="", max_length=120),
    sort: str = Query(default="page_views"),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    db: Session = Depends(get_db),
    _user: User = Depends(require_roles(*_ADMIN_ROLES)),
):
    return insights.pages_analytics(
        db, _range(preset, date_from, date_to), search=q, sort=sort, page=page, page_size=page_size
    )


@admin_router.get("/features")
def admin_features(
    preset: str | None = Query(default="last_7_days"),
    date_from: str | None = Query(default=None, alias="from"),
    date_to: str | None = Query(default=None, alias="to"),
    sort: str = Query(default="events"),
    db: Session = Depends(get_db),
    _user: User = Depends(require_roles(*_ADMIN_ROLES)),
):
    return insights.features_analytics(db, _range(preset, date_from, date_to), sort=sort)


@admin_router.get("/events")
def admin_events(
    preset: str | None = Query(default="last_7_days"),
    date_from: str | None = Query(default=None, alias="from"),
    date_to: str | None = Query(default=None, alias="to"),
    event_name: str = Query(default="", max_length=80),
    category: str = Query(default="", max_length=60),
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=100),
    db: Session = Depends(get_db),
    _user: User = Depends(require_roles(*_ADMIN_ROLES)),
):
    data = insights.events_analytics(
        db,
        _range(preset, date_from, date_to),
        event_name=event_name,
        category=category,
        page=page,
        page_size=page_size,
    )
    data["categories"] = insights.event_categories(db)
    return data


@admin_router.get("/sources")
def admin_sources(
    preset: str | None = Query(default="last_7_days"),
    date_from: str | None = Query(default=None, alias="from"),
    date_to: str | None = Query(default=None, alias="to"),
    db: Session = Depends(get_db),
    _user: User = Depends(require_roles(*_ADMIN_ROLES)),
):
    return insights.sources_analytics(db, _range(preset, date_from, date_to))


@admin_router.get("/devices")
def admin_devices(
    preset: str | None = Query(default="last_7_days"),
    date_from: str | None = Query(default=None, alias="from"),
    date_to: str | None = Query(default=None, alias="to"),
    db: Session = Depends(get_db),
    _user: User = Depends(require_roles(*_ADMIN_ROLES)),
):
    return insights.devices_analytics(db, _range(preset, date_from, date_to))


@admin_router.get("/settings")
def admin_get_settings(
    db: Session = Depends(get_db),
    _user: User = Depends(require_roles(*_ADMIN_ROLES)),
):
    cfg = _cfg(db)
    return {
        "settings": cfg.as_dict(),
        "status": analytics_settings.get_status(db),
        "storage": insights.storage_status(db),
        "tracking": {
            "rate_limit_per_min": settings.analytics_rate_limit_per_min,
            "aggregate_interval_minutes": settings.analytics_aggregate_interval_minutes,
        },
    }


@admin_router.put("/settings")
def admin_update_settings(
    payload: SettingsPayload,
    db: Session = Depends(get_db),
    _user: User = Depends(require_roles(*_ADMIN_ROLES)),
):
    data = {key: value for key, value in payload.model_dump().items() if value is not None}
    cfg = analytics_settings.update(db, data)
    return {"ok": True, "settings": cfg.as_dict(), "status": analytics_settings.get_status(db)}


@admin_router.post("/aggregate")
def admin_run_aggregation(
    days_back: int = Query(default=7, ge=1, le=90),
    db: Session = Depends(get_db),
    _user: User = Depends(require_roles(*_ADMIN_ROLES)),
):
    """Chạy tổng hợp theo yêu cầu (idempotent — chạy lại không cộng trùng)."""
    return aggregation.run_aggregation(db, days_back=days_back)


@admin_router.get("/registry")
def admin_registry(
    db: Session = Depends(get_db),
    _user: User = Depends(require_roles(*_ADMIN_ROLES)),
):
    tracking.ensure_registry(db)
    rows = db.query(AnalyticsEventRegistry).order_by(AnalyticsEventRegistry.event_category, AnalyticsEventRegistry.event_name).all()
    return [
        {
            "id": row.id,
            "event_name": row.event_name,
            "event_category": row.event_category,
            "description": row.description,
            "is_enabled": row.is_enabled,
        }
        for row in rows
    ]


@admin_router.post("/registry", status_code=201)
def admin_create_event(
    payload: RegistryPayload,
    db: Session = Depends(get_db),
    _user: User = Depends(require_roles(*_ADMIN_ROLES)),
):
    name = payload.event_name.strip().lower()
    if not tracking.is_valid_event_name(name):
        raise HTTPException(status_code=400, detail="Tên event không hợp lệ.")
    if db.query(AnalyticsEventRegistry).filter(AnalyticsEventRegistry.event_name == name).first():
        raise HTTPException(status_code=400, detail="Event đã tồn tại.")
    row = AnalyticsEventRegistry(
        event_name=name,
        event_category=payload.event_category if payload.event_category in tracking.CATEGORIES else "other",
        description=payload.description[:300],
        is_enabled=payload.is_enabled,
    )
    db.add(row)
    db.commit()
    return {"id": row.id, "event_name": row.event_name}


@admin_router.put("/registry/{event_id}")
def admin_toggle_event(
    event_id: int,
    payload: RegistryPayload,
    db: Session = Depends(get_db),
    _user: User = Depends(require_roles(*_ADMIN_ROLES)),
):
    row = db.query(AnalyticsEventRegistry).filter(AnalyticsEventRegistry.id == event_id).first()
    if row is None:
        raise HTTPException(status_code=404, detail="Event không tồn tại.")
    row.is_enabled = payload.is_enabled
    if payload.description:
        row.description = payload.description[:300]
    db.commit()
    return {"ok": True, "is_enabled": row.is_enabled}


@admin_router.get("/export")
def admin_export(
    kind: str = Query(default="overview"),
    preset: str | None = Query(default="last_7_days"),
    date_from: str | None = Query(default=None, alias="from"),
    date_to: str | None = Query(default=None, alias="to"),
    db: Session = Depends(get_db),
    _user: User = Depends(require_roles(*_ADMIN_ROLES)),
):
    rng = _range(preset, date_from, date_to)
    try:
        headers, rows = insights.export_table(db, kind, rng)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    buffer = io.StringIO()
    buffer.write("\ufeff")  # BOM để Excel nhận UTF-8
    writer = csv.writer(buffer)
    writer.writerow(headers)
    writer.writerows(rows)
    buffer.seek(0)
    filename = f"vinafintech-analytics-{kind}-{rng.start.isoformat()}_{rng.end.isoformat()}.csv"
    return StreamingResponse(
        iter([buffer.getvalue()]),
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{filename}"', "Cache-Control": "no-store"},
    )


@admin_router.get("/status")
def admin_status(
    db: Session = Depends(get_db),
    _user: User = Depends(require_roles(*_ADMIN_ROLES)),
):
    return {
        "settings": _cfg(db).as_dict(),
        "status": analytics_settings.get_status(db),
        "storage": insights.storage_status(db),
        "server_time_utc": datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%SZ"),
    }
