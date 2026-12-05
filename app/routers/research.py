"""API VinaFintech Research Center (báo cáo phân tích).

Public  : /api/research/*        — website công khai (chỉ báo cáo đang hiển thị và đã
                                   được quản trị duyệt nội dung AI).
Admin   : /api/admin/research/*  — trang quản trị (cần vai trò quản trị).

Mọi thao tác nặng (crawl, tải PDF, AI) chỉ TẠO JOB rồi trả về ngay — worker nền xử lý
(xem app/services/research_scheduler.py), không chạy trong request HTTP.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.dependencies import require_roles
from app.db import get_db
from app.models import ResearchReport, ResearchReportBlocklist, ResearchReportSymbol, ResearchSource, RoleEnum, User
from app.services import research_crawler, research_scheduler, research_service, research_slug

router = APIRouter(tags=["research"])

_RESEARCH_ROLES = (RoleEnum.super_admin, RoleEnum.admin, RoleEnum.content_manager)

SOURCE_TYPES = ("html", "rss", "json", "manual")


# ---------------------------------------------------------------------------
# Schemas
# ---------------------------------------------------------------------------


class SourcePayload(BaseModel):
    code: str | None = None
    name: str | None = None
    short_name: str | None = None
    website: str | None = None
    listing_url: str | None = None
    crawler_type: str | None = None
    link_selector: str | None = None
    crawler_config: str | None = None
    default_report_type: str | None = None
    base_url: str | None = None
    enabled: bool | None = None
    sync_interval_minutes: int | None = Field(default=None, ge=15, le=10080)
    error_interval_minutes: int | None = Field(default=None, ge=15, le=10080)
    logo_url: str | None = None
    notes: str | None = None
    sort_order: int | None = None


class ReportUpdatePayload(BaseModel):
    title: str | None = None
    report_type: str | None = None
    published_at: str | None = None
    analyst: str | None = None
    industry: str | None = None
    recommendation: str | None = None
    target_price: float | None = None
    price_at_report: float | None = None
    symbols: list[str] | str | None = None
    is_visible: bool | None = None
    pdf_allowed: bool | None = None
    ai_approved: bool | None = None


class ManualReportPayload(BaseModel):
    source_id: int
    title: str = Field(min_length=5, max_length=500)
    url: str = ""
    pdf_url: str = ""
    report_type: str = "company"
    published_at: str | None = None
    symbols: list[str] | str | None = None


class ConfigPayload(BaseModel):
    auto_sync_enabled: bool | None = None
    ai_enabled: bool | None = None
    scheduler_tick_minutes: int | None = Field(default=None, ge=1, le=120)
    max_reports_per_run: int | None = Field(default=None, ge=1, le=200)
    max_ai_per_run: int | None = Field(default=None, ge=0, le=100)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------


@router.get("/research/stats")
def research_stats(db: Session = Depends(get_db)):
    return research_service.public_stats(db)


@router.get("/research/sources")
def research_sources(db: Session = Depends(get_db)):
    return research_service.source_options(db)


@router.get("/research/types")
def research_types():
    return research_service.report_types()


@router.get("/research/symbols")
def research_symbols(
    q: str = "",
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
):
    return research_service.symbol_options(db, q=q, limit=limit)


@router.get("/research/reports")
def research_reports(
    q: str = "",
    source: int | None = None,
    source_code: str = "",
    type: str = "",
    symbol: str = "",
    symbols: str = "",
    date_from: str = "",
    date_to: str = "",
    sort: str = "newest",
    page: int = Query(1, ge=1),
    page_size: int = Query(12, ge=1, le=60),
    db: Session = Depends(get_db),
):
    return research_service.list_reports(
        db,
        q=q or None,
        source_id=source,
        source_code=source_code or None,
        report_type=type or None,
        symbol=symbol or None,
        symbols=research_service.parse_symbols(symbols) if symbols else None,
        date_from=date_from or None,
        date_to=date_to or None,
        sort=sort,
        page=page,
        page_size=page_size,
        approved_only=True,
    )


@router.get("/research/reports/{report_key}")
def research_report_detail(report_key: str, db: Session = Depends(get_db)):
    """Chi tiết báo cáo: nhận slug SEO hoặc id (id để tương thích link cũ)."""
    key = (report_key or "").strip()
    if key.isdigit():
        report = research_service.get_report(db, int(key), visible_only=True, approved_only=True)
    else:
        report = research_service.get_report_by_slug(db, key, visible_only=True, approved_only=True)
    if report is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy báo cáo")
    data = research_service.report_to_dict(db, report, detail=True)
    data["related"] = research_service.related_reports(db, report, limit=5)
    return data


@router.get("/research/stock/{symbol}")
def research_stock_reports(
    symbol: str,
    limit: int = Query(5, ge=1, le=20),
    db: Session = Depends(get_db),
):
    result = research_service.list_reports(
        db, symbol=symbol, sort="newest", page=1, page_size=limit, approved_only=True
    )
    result["symbol"] = (symbol or "").strip().upper()
    return result


# ---------------------------------------------------------------------------
# Admin API
# ---------------------------------------------------------------------------


def _actor(user: User) -> str:
    return f"{user.email} (#{user.id})"


@router.get("/admin/research/stats")
def admin_stats(
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*_RESEARCH_ROLES)),
):
    return research_service.admin_stats(db)


@router.get("/admin/research/sources")
def admin_sources(
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*_RESEARCH_ROLES)),
):
    rows = db.query(ResearchSource).order_by(ResearchSource.sort_order, ResearchSource.name).all()
    return [research_service.source_to_dict(row) for row in rows]


def _validate_source_payload(payload: SourcePayload, *, creating: bool) -> dict[str, Any]:
    data = {key: value for key, value in payload.model_dump(exclude_unset=True).items() if value is not None}
    if creating:
        if not (data.get("code") or "").strip().lower():
            raise HTTPException(status_code=400, detail="Thiếu mã nguồn (code)")
        if not (data.get("name") or "").strip():
            raise HTTPException(status_code=400, detail="Thiếu tên nguồn")
    if "code" in data:
        data["code"] = str(data["code"]).strip().lower().replace(" ", "-")[:50]
    if "crawler_type" in data and data["crawler_type"] not in SOURCE_TYPES:
        raise HTTPException(status_code=400, detail=f"crawler_type phải là một trong {SOURCE_TYPES}")
    if "default_report_type" in data and data["default_report_type"] not in research_crawler.REPORT_TYPES:
        raise HTTPException(status_code=400, detail="default_report_type không hợp lệ")
    return data


@router.post("/admin/research/sources")
def create_source(
    payload: SourcePayload,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*_RESEARCH_ROLES)),
):
    data = _validate_source_payload(payload, creating=True)
    data.setdefault("crawler_type", "html")
    source = ResearchSource(**data)
    db.add(source)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Mã nguồn đã tồn tại")
    db.refresh(source)
    research_crawler.add_log(db, stage="system", message=f"Thêm nguồn {source.name} ({_actor(user)})")
    return research_service.source_to_dict(source)


@router.put("/admin/research/sources/{source_id}")
def update_source(
    source_id: int,
    payload: SourcePayload,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*_RESEARCH_ROLES)),
):
    source = db.query(ResearchSource).filter(ResearchSource.id == source_id).first()
    if source is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy nguồn")
    data = _validate_source_payload(payload, creating=False)
    for key, value in data.items():
        setattr(source, key, value)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise HTTPException(status_code=409, detail="Mã nguồn đã tồn tại")
    db.refresh(source)
    research_crawler.add_log(db, stage="system", message=f"Cập nhật nguồn {source.name} ({_actor(user)})",
                             source_id=source.id)
    return research_service.source_to_dict(source)


@router.post("/admin/research/sources/{source_id}/toggle")
def toggle_source(
    source_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*_RESEARCH_ROLES)),
):
    source = db.query(ResearchSource).filter(ResearchSource.id == source_id).first()
    if source is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy nguồn")
    source.enabled = not bool(source.enabled)
    db.commit()
    research_crawler.add_log(
        db, stage="system",
        message=f"{'Bật' if source.enabled else 'Tắt'} thu thập nguồn {source.name} ({_actor(user)})",
        source_id=source.id,
    )
    return research_service.source_to_dict(source)


@router.post("/admin/research/sources/{source_id}/crawl")
def crawl_source(
    source_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*_RESEARCH_ROLES)),
):
    source = db.query(ResearchSource).filter(ResearchSource.id == source_id).first()
    if source is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy nguồn")
    job = research_scheduler.enqueue_job(db, job_type="crawl", source_id=source.id, triggered_by=_actor(user))
    return research_service.job_to_dict(job)


@router.post("/admin/research/sources/{source_id}/test")
def test_source(
    source_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*_RESEARCH_ROLES)),
):
    source = db.query(ResearchSource).filter(ResearchSource.id == source_id).first()
    if source is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy nguồn")
    job = research_scheduler.enqueue_job(db, job_type="check", source_id=source.id, triggered_by=_actor(user))
    return research_service.job_to_dict(job)


@router.post("/admin/research/sync")
def sync_all(
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*_RESEARCH_ROLES)),
):
    job = research_scheduler.enqueue_job(db, job_type="sync_all", triggered_by=_actor(user))
    return research_service.job_to_dict(job)


@router.get("/admin/research/jobs")
def admin_jobs(
    status: str = "",
    job_type: str = "",
    source_id: int | None = None,
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*_RESEARCH_ROLES)),
):
    return research_service.list_jobs(
        db, status=status or None, job_type=job_type or None, source_id=source_id, limit=limit
    )


@router.get("/admin/research/logs")
def admin_logs(
    level: str = "",
    stage: str = "",
    source_id: int | None = None,
    report_id: int | None = None,
    q: str = "",
    limit: int = Query(100, ge=1, le=500),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*_RESEARCH_ROLES)),
):
    return research_service.list_logs(
        db, level=level or None, stage=stage or None, source_id=source_id,
        report_id=report_id, q=q or None, limit=limit,
    )


@router.get("/admin/research/reports")
def admin_reports(
    q: str = "",
    source: int | None = None,
    type: str = "",
    symbol: str = "",
    ai_status: str = "",
    date_from: str = "",
    date_to: str = "",
    visible: str = "",
    sort: str = "newest",
    deleted: str = "",
    page: int = Query(1, ge=1),
    page_size: int = Query(20, ge=1, le=60),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*_RESEARCH_ROLES)),
):
    result = research_service.list_reports(
        db,
        q=q or None,
        source_id=source,
        report_type=type or None,
        symbol=symbol or None,
        ai_status=ai_status or None,
        date_from=date_from or None,
        date_to=date_to or None,
        sort=sort,
        page=page,
        page_size=page_size,
        visible_only=False,
        visible=None if visible not in ("true", "false") else visible == "true",
        admin=True,
        deleted=deleted == "true",
    )
    return result


@router.get("/admin/research/reports/{report_id}")
def admin_report_detail(
    report_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*_RESEARCH_ROLES)),
):
    report = research_service.get_report(db, report_id, visible_only=False, admin=True)
    if report is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy báo cáo")
    return research_service.report_to_dict(db, report, detail=True, admin=True)


@router.post("/admin/research/reports")
def create_manual_report(
    payload: ManualReportPayload,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*_RESEARCH_ROLES)),
):
    source = db.query(ResearchSource).filter(ResearchSource.id == payload.source_id).first()
    if source is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy nguồn")
    if not (payload.url or payload.pdf_url).strip():
        raise HTTPException(status_code=400, detail="Cần URL báo cáo hoặc URL PDF")
    report = ResearchReport(
        source_id=source.id,
        source_name=source.name,
        source_code=source.code,
        title=payload.title.strip(),
        slug=research_slug.build_unique_slug(db, payload.title.strip()),
        url=(payload.url or "").strip(),
        pdf_url=(payload.pdf_url or "").strip(),
        report_type=payload.report_type if payload.report_type in research_crawler.REPORT_TYPES else "company",
        published_at=research_crawler.parse_date(payload.published_at or ""),
        download_status="pending",
        ai_status="pending",
        is_visible=True,
    )
    db.add(report)
    db.flush()
    symbols = research_service.parse_symbols(payload.symbols) or research_pdf_symbols(report.title)
    for sym in symbols:
        db.add(ResearchReportSymbol(report_id=report.id, symbol=sym))
    source.total_reports = db.query(ResearchReport).filter(
        ResearchReport.source_id == source.id, ResearchReport.deleted_at.is_(None)
    ).count()
    db.commit()
    job = research_scheduler.enqueue_job(db, job_type="process", triggered_by=_actor(user))
    return {"report": research_service.report_to_dict(db, report, admin=True), "job": research_service.job_to_dict(job)}


def research_pdf_symbols(title: str) -> list[str]:
    from app.services.research_pdf import extract_symbols

    return extract_symbols(title)


@router.patch("/admin/research/reports/{report_id}")
def update_report(
    report_id: int,
    payload: ReportUpdatePayload,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*_RESEARCH_ROLES)),
):
    report = db.query(ResearchReport).filter(ResearchReport.id == report_id).first()
    if report is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy báo cáo")
    data = payload.model_dump(exclude_unset=True)

    if "report_type" in data:
        report_type_value = str(data.get("report_type") or "").strip()
        if not report_type_value:
            data.pop("report_type")  # để trống = không đổi loại báo cáo
        elif report_type_value not in research_crawler.REPORT_TYPES:
            raise HTTPException(status_code=400, detail="Loại báo cáo không hợp lệ")
    title_changed = "title" in data and str(data.get("title") or "").strip() != (report.title or "").strip()
    if "published_at" in data:
        value = data.pop("published_at")
        report.published_at = research_crawler.parse_date(value or "") if value else None
    if "symbols" in data:
        research_crawler.set_report_symbols(db, report, research_service.parse_symbols(data.pop("symbols")))
    for field in ("title", "report_type", "analyst", "industry", "recommendation", "target_price",
                  "price_at_report", "is_visible", "pdf_allowed", "ai_approved"):
        if field in data:
            setattr(report, field, data[field])
    if report.target_price and report.price_at_report:
        report.upside_pct = round((report.target_price / report.price_at_report - 1) * 100, 2)
    # Sửa tiêu đề → sinh lại slug để link /BaoCaoPhanTich/{slug} trên website đổi theo.
    if title_changed or not (report.slug or "").strip():
        report.slug = research_slug.build_unique_slug(db, report.title or "", exclude_id=report.id)
    report.meta_edited_by = _actor(user)
    db.commit()
    db.refresh(report)
    research_crawler.add_log(
        db, stage="system", message=f"Sửa metadata báo cáo #{report.id} ({_actor(user)})",
        source_id=report.source_id, report_id=report.id,
    )
    return research_service.report_to_dict(db, report, detail=True, admin=True)


@router.post("/admin/research/reports/{report_id}/approve")
def approve_report_ai(
    report_id: int,
    approved: bool = Query(True),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*_RESEARCH_ROLES)),
):
    report = db.query(ResearchReport).filter(ResearchReport.id == report_id).first()
    if report is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy báo cáo")
    if report.ai_status != "done":
        raise HTTPException(status_code=400, detail="AI chưa phân tích xong báo cáo này")
    report.ai_approved = bool(approved)
    db.commit()
    research_crawler.add_log(
        db, stage="ai", message=f"{'Duyệt' if approved else 'Bỏ duyệt'} kết quả AI báo cáo #{report.id} ({_actor(user)})",
        source_id=report.source_id, report_id=report.id,
    )
    return research_service.report_to_dict(db, report, detail=True, admin=True)


@router.post("/admin/research/reports/{report_id}/ai")
def rerun_ai(
    report_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*_RESEARCH_ROLES)),
):
    report = db.query(ResearchReport).filter(ResearchReport.id == report_id).first()
    if report is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy báo cáo")
    if report.download_status != "done":
        raise HTTPException(status_code=400, detail="Báo cáo chưa trích xuất xong nội dung")
    report.ai_status = "pending"
    report.ai_error = ""
    db.commit()
    job = research_scheduler.enqueue_job(db, job_type="ai", report_id=report.id, triggered_by=_actor(user))
    return research_service.job_to_dict(job)


@router.post("/admin/research/reports/{report_id}/process")
def reprocess_report(
    report_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*_RESEARCH_ROLES)),
):
    report = db.query(ResearchReport).filter(ResearchReport.id == report_id).first()
    if report is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy báo cáo")
    report.download_status = "pending"
    report.last_error = ""
    report.ai_status = "pending"
    db.commit()
    job = research_scheduler.enqueue_job(db, job_type="process", triggered_by=_actor(user))
    return research_service.job_to_dict(job)


@router.delete("/admin/research/reports/{report_id}")
def delete_report(
    report_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*_RESEARCH_ROLES)),
):
    """Xoá mềm: chuyển báo cáo sang tab "Đã xoá" thay vì xoá vĩnh viễn khỏi DB."""
    report = db.query(ResearchReport).filter(ResearchReport.id == report_id).first()
    if report is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy báo cáo")
    if report.deleted_at is not None:
        raise HTTPException(status_code=400, detail="Báo cáo đã nằm trong mục Đã xoá")
    report.deleted_at = datetime.utcnow()
    db.commit()
    research_crawler.add_log(
        db, stage="system", message=f"Chuyển báo cáo #{report_id} vào mục Đã xoá ({_actor(user)})",
        source_id=report.source_id, report_id=report.id,
    )
    return {"ok": True}


@router.post("/admin/research/reports/{report_id}/restore")
def restore_report(
    report_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*_RESEARCH_ROLES)),
):
    """Khôi phục báo cáo đã xoá về tab "Quản lý báo cáo"."""
    report = db.query(ResearchReport).filter(ResearchReport.id == report_id).first()
    if report is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy báo cáo")
    if report.deleted_at is None:
        raise HTTPException(status_code=400, detail="Báo cáo chưa bị xoá")
    report.deleted_at = None
    db.commit()
    research_crawler.add_log(
        db, stage="system", message=f"Khôi phục báo cáo #{report_id} ({_actor(user)})",
        source_id=report.source_id, report_id=report.id,
    )
    return research_service.report_to_dict(db, report, detail=True, admin=True)


@router.delete("/admin/research/reports/{report_id}/purge")
def purge_report(
    report_id: int,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*_RESEARCH_ROLES)),
):
    """Xoá vĩnh viễn báo cáo (kể cả báo cáo trong mục Đã xoá) và chặn crawler thu thập lại."""
    report = db.query(ResearchReport).filter(ResearchReport.id == report_id).first()
    if report is None:
        raise HTTPException(status_code=404, detail="Không tìm thấy báo cáo")
    # Chặn tái thu thập: lưu URL + file_hash vào blocklist trước khi xoá hẳn.
    if (report.url or report.file_hash):
        db.add(ResearchReportBlocklist(
            source_id=report.source_id,
            url=(report.url or "").strip()[:1000],
            file_hash=(report.file_hash or "").strip()[:64],
            title=(report.title or "")[:500],
        ))
    db.query(ResearchReportSymbol).filter(ResearchReportSymbol.report_id == report.id).delete(synchronize_session=False)
    db.delete(report)
    db.commit()
    research_crawler.add_log(db, stage="system", message=f"Xoá vĩnh viễn báo cáo #{report_id} ({_actor(user)})")
    return {"ok": True}


@router.get("/admin/research/ai")
def ai_overview(
    limit: int = Query(50, ge=1, le=200),
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*_RESEARCH_ROLES)),
):
    return research_service.ai_overview(db, limit=limit)


@router.get("/admin/research/settings")
def get_settings(
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*_RESEARCH_ROLES)),
):
    return research_service.get_config(db)


@router.put("/admin/research/settings")
def update_settings(
    payload: ConfigPayload,
    db: Session = Depends(get_db),
    user: User = Depends(require_roles(*_RESEARCH_ROLES)),
):
    config = research_service.save_config(db, payload.model_dump(exclude_unset=True))
    research_crawler.add_log(db, stage="system", message=f"Cập nhật cấu hình Research Center ({_actor(user)})")
    return config
