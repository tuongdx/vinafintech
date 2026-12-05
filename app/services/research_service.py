"""Nghiệp vụ VinaFintech Research Center — truy vấn, thống kê, cấu hình, seed nguồn.

Router (app/routers/research.py) chỉ gọi các hàm ở đây; crawler/AI nằm ở
research_crawler.py / research_ai.py và CHỈ chạy trong tác vụ nền.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timedelta
from typing import Any, Iterable

from sqlalchemy import func, or_
from sqlalchemy.orm import Session

from app.core.config import settings
from app.models import ResearchJob, ResearchLog, ResearchReport, ResearchReportSymbol, ResearchSource, Setting
from app.services.research_crawler import REPORT_TYPES, get_report_symbols

logger = logging.getLogger("vinafintech.research.service")

SETTING_PREFIX = "research."

DEFAULT_CONFIG: dict[str, Any] = {
    "auto_sync_enabled": bool(settings.research_auto_sync_enabled),
    "ai_enabled": bool(settings.research_ai_enabled),
    "scheduler_tick_minutes": 15,
    "max_reports_per_run": 20,
    "max_ai_per_run": 5,
}

# (code, name, short_name, website, listing_url, crawler_type, default_report_type, enabled, notes)
# Chỉ thu thập báo cáo từ 4 nguồn được phép: ACBS, KB Securities (KBSV), BSC, SHS.
# ACBS đã kiểm chứng công khai được nên bật sẵn; KBSV/BSC/SHS cần admin cấu hình URL
# trong "Quản lý nguồn báo cáo" trước khi bật thu thập.
SEED_SOURCES: tuple[tuple[str, str, str, str, str, str, str, bool, str], ...] = (
    ("acbs", "ACBS", "ACBS", "https://acbs.com.vn", "https://acbs.com.vn/trung-tam-phan-tich/bao-cao-doanh-nghiep", "html", "company", True,
     "Đã kiểm chứng: trang danh sách + trang chi tiết có link PDF; crawler tự duyệt phân trang (6 báo cáo/trang)."),
    ("kbsv", "KB Securities (KBSV)", "KBSV", "https://www.kbsec.com.vn", "", "manual", "company", False,
     "Cần cấu hình URL danh sách báo cáo."),
    ("bsc", "BSC", "BSC", "https://www.bsc.com.vn", "", "manual", "company", False,
     "Cần cấu hình URL danh sách báo cáo."),
    ("shs", "SHS", "SHS", "https://www.shs.com.vn", "", "manual", "company", False,
     "Cần cấu hình URL danh sách báo cáo."),
)

# Mã các nguồn cũ đã bị loại khỏi SEED_SOURCES. ``ensure_seed_sources`` xoá chúng
# (kèm báo cáo đã thu thập) để hệ thống chỉ lấy báo cáo từ ACBS, KBSV, BSC, SHS.
REMOVED_SOURCE_CODES: frozenset[str] = frozenset({
    "ssi", "vndirect", "vietcap", "mbs", "vcbs", "hsc", "fpts",
    "mirae", "vdsc", "dsc", "vps", "phs", "yuanta",
})


def _utcnow() -> datetime:
    return datetime.utcnow()


def _iso(value: datetime | None, *, date_only: bool = False) -> str | None:
    if value is None:
        return None
    if date_only:
        return value.date().isoformat()
    return value.isoformat() + ("" if value.tzinfo else "Z")


def ensure_seed_sources(db: Session) -> None:
    """Thêm các nguồn ban đầu (idempotent). Không ghi đè cấu hình admin đã sửa."""
    existing = {row.code for row in db.query(ResearchSource.code).all()}
    added = 0
    for order, (code, name, short, website, listing, crawler_type, default_type, enabled, notes) in enumerate(SEED_SOURCES):
        if code in existing:
            continue
        db.add(ResearchSource(
            code=code, name=name, short_name=short, website=website, listing_url=listing,
            crawler_type=crawler_type, default_report_type=default_type, enabled=enabled,
            notes=notes, sort_order=order * 10,
            # Đặt mốc đồng bộ ban đầu = hiện tại → lần tự động đầu tiên chạy sau đúng chu kỳ.
            last_sync_at=_utcnow(),
        ))
        added += 1
    if added:
        db.commit()
        logger.info("Đã thêm %d nguồn Research Center", added)
    _remove_retired_sources(db)


def _remove_retired_sources(db: Session) -> None:
    """Xoá các nguồn đã bị loại (kèm báo cáo) — chỉ lấy báo cáo từ 4 nguồn được phép."""
    retired = (
        db.query(ResearchSource)
        .filter(ResearchSource.code.in_(REMOVED_SOURCE_CODES))
        .all()
    )
    if not retired:
        return
    for source in retired:
        report_ids = [
            row[0]
            for row in db.query(ResearchReport.id)
            .filter(ResearchReport.source_id == source.id)
            .all()
        ]
        if report_ids:
            db.query(ResearchReportSymbol).filter(
                ResearchReportSymbol.report_id.in_(report_ids)
            ).delete(synchronize_session=False)
            db.query(ResearchReport).filter(
                ResearchReport.id.in_(report_ids)
            ).delete(synchronize_session=False)
        db.delete(source)
        logger.info("Đã xoá nguồn %s (%s) và %d báo cáo", source.name, source.code, len(report_ids))
    db.commit()


# ---------------------------------------------------------------------------
# Cấu hình (bảng settings, key research.*)
# ---------------------------------------------------------------------------


def get_config(db: Session) -> dict[str, Any]:
    config = dict(DEFAULT_CONFIG)
    rows = db.query(Setting).filter(Setting.key.like(f"{SETTING_PREFIX}%")).all()
    for row in rows:
        key = row.key[len(SETTING_PREFIX):]
        if key not in config:
            continue
        raw = (row.value or "").strip()
        default = config[key]
        if isinstance(default, bool):
            config[key] = raw.lower() in ("1", "true", "yes", "on")
        elif isinstance(default, int):
            try:
                config[key] = int(raw)
            except ValueError:
                pass
        else:
            config[key] = raw
    config["scheduler_tick_minutes"] = max(1, min(120, int(config["scheduler_tick_minutes"])))
    config["max_reports_per_run"] = max(1, min(200, int(config["max_reports_per_run"])))
    config["max_ai_per_run"] = max(0, min(100, int(config["max_ai_per_run"])))
    return config


def save_config(db: Session, payload: dict[str, Any]) -> dict[str, Any]:
    for key, default in DEFAULT_CONFIG.items():
        if key not in payload:
            continue
        value = payload[key]
        if isinstance(default, bool):
            text = "true" if bool(value) else "false"
        elif isinstance(default, int):
            try:
                text = str(int(value))
            except (TypeError, ValueError):
                continue
        else:
            text = str(value or "")
        full_key = SETTING_PREFIX + key
        row = db.query(Setting).filter(Setting.key == full_key).first()
        if row is None:
            db.add(Setting(key=full_key, value=text))
        else:
            row.value = text
    db.commit()
    return get_config(db)


# ---------------------------------------------------------------------------
# Serializer
# ---------------------------------------------------------------------------


def source_to_dict(source: ResearchSource) -> dict[str, Any]:
    return {
        "id": source.id,
        "code": source.code,
        "name": source.name,
        "short_name": source.short_name,
        "website": source.website,
        "listing_url": source.listing_url,
        "crawler_type": source.crawler_type,
        "link_selector": source.link_selector,
        "crawler_config": source.crawler_config,
        "default_report_type": source.default_report_type,
        "default_report_type_label": REPORT_TYPES.get(source.default_report_type, source.default_report_type),
        "base_url": source.base_url,
        "enabled": bool(source.enabled),
        "sync_interval_minutes": source.sync_interval_minutes,
        "error_interval_minutes": source.error_interval_minutes,
        "last_sync_at": _iso(source.last_sync_at),
        "last_status": source.last_status,
        "last_error": source.last_error,
        "consecutive_failures": source.consecutive_failures,
        "total_reports": source.total_reports,
        "logo_url": source.logo_url,
        "notes": source.notes,
        "sort_order": source.sort_order,
        "created_at": _iso(source.created_at),
        "updated_at": _iso(source.updated_at),
    }


def report_to_dict(db: Session, report: ResearchReport, *, detail: bool = False,
                   admin: bool = False, symbols: Iterable[str] | None = None) -> dict[str, Any]:
    source = None
    if report.source_id:
        source = db.query(ResearchSource).filter(ResearchSource.id == report.source_id).first()
    symbol_list = list(symbols) if symbols is not None else get_report_symbols(db, report.id)
    ai_approved = bool(report.ai_approved)
    slug = (report.slug or "").strip() or str(report.id)
    data: dict[str, Any] = {
        "id": report.id,
        "slug": slug,
        "path": f"/BaoCaoPhanTich/{slug}",
        "title": report.title,
        "source_id": report.source_id,
        "source_code": report.source_code or (source.code if source else ""),
        "source_name": report.source_name or (source.name if source else ""),
        "source_logo": (source.logo_url if source else "") or "",
        "report_type": report.report_type,
        "report_type_label": REPORT_TYPES.get(report.report_type, report.report_type),
        "published_at": _iso(report.published_at, date_only=True),
        "analyst": report.analyst,
        "industry": report.industry,
        "symbols": symbol_list,
        "recommendation": report.recommendation,
        "target_price": report.target_price,
        "price_at_report": report.price_at_report,
        "upside_pct": report.upside_pct,
        "ai_status": report.ai_status,
        "ai_approved": ai_approved,
        "ai_recommendation": report.ai_recommendation if ai_approved else "",
        "ai_target_price": report.ai_target_price if ai_approved else None,
        "has_ai_summary": bool(ai_approved and report.ai_summary),
        # Tóm tắt ngắn đã duyệt — dùng cho danh sách/card (không lộ nội dung AI chưa duyệt).
        "ai_summary_short": (report.ai_summary[:240] if ai_approved and report.ai_summary else ""),
        "is_visible": bool(report.is_visible),
        "pdf_allowed": bool(report.pdf_allowed),
        "source_url": report.url,
        "pdf_url": report.pdf_url if report.pdf_allowed else "",
        "created_at": _iso(report.created_at),
        "updated_at": _iso(report.updated_at),
    }
    if detail:
        data["ai_summary"] = report.ai_summary if ai_approved else ""
        data["ai_thesis"] = report.ai_thesis if ai_approved else ""
        data["ai_growth_drivers"] = report.ai_growth_drivers if ai_approved else ""
        data["ai_business_results"] = report.ai_business_results if ai_approved else ""
        data["ai_forecast"] = report.ai_forecast if ai_approved else ""
        data["ai_valuation"] = report.ai_valuation if ai_approved else ""
        data["ai_risks"] = report.ai_risks if ai_approved else ""
        data["ai_conclusion"] = report.ai_conclusion if ai_approved else ""
        data["ai_updated_at"] = _iso(report.ai_updated_at)
        data["page_count"] = report.page_count
        data["content_chars"] = report.content_chars
        data["ocr_used"] = bool(report.ocr_used)
    if admin:
        data.update({
            "download_status": report.download_status,
            "parse_engine": report.parse_engine,
            "last_error": report.last_error,
            "file_hash": report.file_hash,
            "content_preview": (report.content_text or "")[:1500],
            "content_chars": report.content_chars,
            "page_count": report.page_count,
            "ocr_used": bool(report.ocr_used),
            "ai_model": report.ai_model,
            "ai_tokens_in": report.ai_tokens_in,
            "ai_tokens_out": report.ai_tokens_out,
            "ai_cost_usd": report.ai_cost_usd,
            "ai_error": report.ai_error,
            "ai_updated_at": _iso(report.ai_updated_at),
            "ai_recommendation": report.ai_recommendation,
            "ai_target_price": report.ai_target_price,
            "ai_summary": report.ai_summary,
            "ai_thesis": report.ai_thesis,
            "ai_growth_drivers": report.ai_growth_drivers,
            "ai_business_results": report.ai_business_results,
            "ai_forecast": report.ai_forecast,
            "ai_valuation": report.ai_valuation,
            "ai_risks": report.ai_risks,
            "ai_conclusion": report.ai_conclusion,
            "meta_edited_by": report.meta_edited_by,
            "deleted_at": _iso(report.deleted_at),
        })
    return data


def job_to_dict(job: ResearchJob) -> dict[str, Any]:
    return {
        "id": job.id,
        "job_type": job.job_type,
        "status": job.status,
        "source_id": job.source_id,
        "source_name": job.source_name,
        "report_id": job.report_id,
        "triggered_by": job.triggered_by,
        "reports_found": job.reports_found,
        "reports_new": job.reports_new,
        "reports_failed": job.reports_failed,
        "ai_processed": job.ai_processed,
        "message": job.message,
        "started_at": _iso(job.started_at),
        "finished_at": _iso(job.finished_at),
        "created_at": _iso(job.created_at),
    }


def log_to_dict(row: ResearchLog) -> dict[str, Any]:
    return {
        "id": row.id,
        "level": row.level,
        "stage": row.stage,
        "message": row.message,
        "source_id": row.source_id,
        "report_id": row.report_id,
        "job_id": row.job_id,
        "duration_ms": row.duration_ms,
        "created_at": _iso(row.created_at),
    }


# ---------------------------------------------------------------------------
# Truy vấn
# ---------------------------------------------------------------------------


def _symbol_subquery(db: Session, symbol: str):
    return db.query(ResearchReportSymbol.report_id).filter(
        ResearchReportSymbol.symbol == symbol.strip().upper()
    )


def list_reports(
    db: Session,
    *,
    q: str | None = None,
    source_id: int | None = None,
    source_code: str | None = None,
    report_type: str | None = None,
    symbol: str | None = None,
    symbols: list[str] | None = None,
    date_from: str | None = None,
    date_to: str | None = None,
    sort: str = "newest",
    page: int = 1,
    page_size: int = 12,
    visible_only: bool = True,
    visible: bool | None = None,
    approved_only: bool = False,
    ai_status: str | None = None,
    admin: bool = False,
    deleted: bool | None = None,
) -> dict[str, Any]:
    query = db.query(ResearchReport)
    if visible_only:
        query = query.filter(ResearchReport.is_visible.is_(True))
    if visible is not None:
        query = query.filter(ResearchReport.is_visible.is_(bool(visible)))
    # Website công khai chỉ trả báo cáo đã được quản trị duyệt nội dung AI.
    if approved_only:
        query = query.filter(ResearchReport.ai_approved.is_(True))
    # Mặc định loại báo cáo đã xoá (tab "Đã xoá" truyền deleted=True để chỉ lấy chúng).
    if deleted:
        query = query.filter(ResearchReport.deleted_at.isnot(None))
    else:
        query = query.filter(ResearchReport.deleted_at.is_(None))
    if source_id:
        query = query.filter(ResearchReport.source_id == source_id)
    if source_code:
        query = query.join(ResearchSource, ResearchSource.id == ResearchReport.source_id).filter(
            ResearchSource.code == source_code.strip().lower()
        )
    if report_type:
        query = query.filter(ResearchReport.report_type == report_type)
    if ai_status:
        query = query.filter(ResearchReport.ai_status == ai_status)
    if symbol:
        query = query.filter(ResearchReport.id.in_(_symbol_subquery(db, symbol)))
    if symbols:
        cleaned = [s.strip().upper() for s in symbols if str(s).strip()]
        if cleaned:
            query = query.filter(
                ResearchReport.id.in_(
                    db.query(ResearchReportSymbol.report_id).filter(ResearchReportSymbol.symbol.in_(cleaned))
                )
            )
    date_column = func.coalesce(ResearchReport.published_at, ResearchReport.created_at)
    if date_from:
        query = query.filter(date_column >= datetime.fromisoformat(date_from[:10]))
    if date_to:
        try:
            end = datetime.fromisoformat(date_to[:10]) + timedelta(days=1)
        except ValueError:
            end = None
        if end:
            query = query.filter(date_column < end)
    if q:
        needle = f"%{q.strip().lower()}%"
        query = query.filter(
            or_(
                func.lower(ResearchReport.title).like(needle),
                func.lower(ResearchReport.source_name).like(needle),
                func.lower(ResearchReport.analyst).like(needle),
                func.lower(ResearchReport.content_text).like(needle),
                ResearchReport.id.in_(
                    db.query(ResearchReportSymbol.report_id).filter(
                        func.lower(ResearchReportSymbol.symbol).like(needle)
                    )
                ),
            )
        )

    total = query.count()
    sort_key = (sort or "newest").lower()
    if sort_key == "oldest":
        query = query.order_by(date_column.asc(), ResearchReport.id.asc())
    elif sort_key == "source":
        query = query.order_by(ResearchReport.source_name.asc(), date_column.desc())
    elif sort_key == "symbol":
        symbol_min = (
            db.query(ResearchReportSymbol.report_id, func.min(ResearchReportSymbol.symbol).label("sym"))
            .group_by(ResearchReportSymbol.report_id)
            .subquery()
        )
        query = query.outerjoin(symbol_min, symbol_min.c.report_id == ResearchReport.id).order_by(
            symbol_min.c.sym.asc(), date_column.desc()
        )
    else:
        query = query.order_by(date_column.desc(), ResearchReport.id.desc())

    page = max(1, int(page or 1))
    page_size = max(1, min(60, int(page_size or 12)))
    rows = query.offset((page - 1) * page_size).limit(page_size).all()
    ids = [row.id for row in rows]
    symbol_map: dict[int, list[str]] = {}
    if ids:
        for row in (
            db.query(ResearchReportSymbol)
            .filter(ResearchReportSymbol.report_id.in_(ids))
            .order_by(ResearchReportSymbol.symbol)
            .all()
        ):
            symbol_map.setdefault(row.report_id, []).append(row.symbol)
    return {
        "items": [report_to_dict(db, row, admin=admin, symbols=symbol_map.get(row.id, [])) for row in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
        "pages": max(1, (total + page_size - 1) // page_size),
        "sort": sort_key,
    }


def get_report(db: Session, report_id: int, *, visible_only: bool = True, approved_only: bool = False,
               admin: bool = False, deleted: bool | None = None) -> ResearchReport | None:
    query = db.query(ResearchReport).filter(ResearchReport.id == report_id)
    if visible_only:
        query = query.filter(ResearchReport.is_visible.is_(True))
    if approved_only:
        query = query.filter(ResearchReport.ai_approved.is_(True))
    if deleted:
        query = query.filter(ResearchReport.deleted_at.isnot(None))
    else:
        query = query.filter(ResearchReport.deleted_at.is_(None))
    return query.first()


def get_report_by_slug(db: Session, slug: str, *, visible_only: bool = True,
                       approved_only: bool = False) -> ResearchReport | None:
    key = (slug or "").strip().lower()
    if not key:
        return None
    query = db.query(ResearchReport).filter(func.lower(ResearchReport.slug) == key)
    if visible_only:
        query = query.filter(ResearchReport.is_visible.is_(True))
    if approved_only:
        query = query.filter(ResearchReport.ai_approved.is_(True))
    query = query.filter(ResearchReport.deleted_at.is_(None))
    return query.first()


def related_reports(db: Session, report: ResearchReport, limit: int = 6) -> dict[str, list[dict[str, Any]]]:
    symbols = get_report_symbols(db, report.id)

    def _rows(query):
        return [report_to_dict(db, row) for row in query.limit(limit).all()]

    same_symbol: list[dict[str, Any]] = []
    if symbols:
        same_symbol = _rows(
            db.query(ResearchReport)
            .filter(
                ResearchReport.id != report.id,
                ResearchReport.is_visible.is_(True),
                ResearchReport.ai_approved.is_(True),
                ResearchReport.deleted_at.is_(None),
                ResearchReport.id.in_(
                    db.query(ResearchReportSymbol.report_id).filter(ResearchReportSymbol.symbol.in_(symbols))
                ),
            )
            .order_by(func.coalesce(ResearchReport.published_at, ResearchReport.created_at).desc(), ResearchReport.id.desc())
        )
    same_source = _rows(
        db.query(ResearchReport)
        .filter(
            ResearchReport.id != report.id,
            ResearchReport.is_visible.is_(True),
            ResearchReport.ai_approved.is_(True),
            ResearchReport.deleted_at.is_(None),
            ResearchReport.source_id == report.source_id,
        )
        .order_by(func.coalesce(ResearchReport.published_at, ResearchReport.created_at).desc(), ResearchReport.id.desc())
    )
    same_industry: list[dict[str, Any]] = []
    if report.industry:
        same_industry = _rows(
            db.query(ResearchReport)
            .filter(
                ResearchReport.id != report.id,
                ResearchReport.is_visible.is_(True),
                ResearchReport.ai_approved.is_(True),
                ResearchReport.deleted_at.is_(None),
                ResearchReport.industry == report.industry,
            )
            .order_by(func.coalesce(ResearchReport.published_at, ResearchReport.created_at).desc(), ResearchReport.id.desc())
        )
    return {"same_symbol": same_symbol, "same_source": same_source, "same_industry": same_industry}


def public_stats(db: Session) -> dict[str, Any]:
    today = datetime.utcnow().date()
    day_start = datetime(today.year, today.month, today.day)
    base = db.query(ResearchReport).filter(
        ResearchReport.is_visible.is_(True),
        ResearchReport.ai_approved.is_(True),
        ResearchReport.deleted_at.is_(None),
    )
    total = base.count()
    today_count = base.filter(
        func.coalesce(ResearchReport.published_at, ResearchReport.created_at) >= day_start
    ).count()
    sources_count = (
        db.query(func.count(func.distinct(ResearchReport.source_id)))
        .filter(ResearchReport.is_visible.is_(True), ResearchReport.ai_approved.is_(True),
                ResearchReport.deleted_at.is_(None))
        .scalar()
        or 0
    )
    symbols_count = (
        db.query(func.count(func.distinct(ResearchReportSymbol.symbol)))
        .join(ResearchReport, ResearchReport.id == ResearchReportSymbol.report_id)
        .filter(ResearchReport.is_visible.is_(True), ResearchReport.ai_approved.is_(True),
                ResearchReport.deleted_at.is_(None))
        .scalar()
        or 0
    )
    latest = base.with_entities(func.max(ResearchReport.created_at)).scalar()
    return {
        "total_reports": total,
        "sources_count": sources_count,
        "reports_today": today_count,
        "symbols_count": int(symbols_count),
        "latest_update": _iso(latest),
    }


def admin_stats(db: Session) -> dict[str, Any]:
    today = datetime.utcnow().date()
    day_start = datetime(today.year, today.month, today.day)
    active = db.query(ResearchReport).filter(ResearchReport.deleted_at.is_(None))
    ai_cost = active.with_entities(func.coalesce(func.sum(ResearchReport.ai_cost_usd), 0.0)).scalar() or 0.0
    ai_tokens_in = active.with_entities(func.coalesce(func.sum(ResearchReport.ai_tokens_in), 0)).scalar() or 0
    ai_tokens_out = active.with_entities(func.coalesce(func.sum(ResearchReport.ai_tokens_out), 0)).scalar() or 0
    running_jobs = db.query(ResearchJob).filter(ResearchJob.status.in_(("queued", "running"))).count()
    error_sources = db.query(ResearchSource).filter(ResearchSource.last_status == "error").count()
    return {
        **public_stats(db),
        "total_all_reports": active.count(),
        "deleted_reports": db.query(ResearchReport).filter(ResearchReport.deleted_at.isnot(None)).count(),
        "sources_total": db.query(ResearchSource).count(),
        "sources_enabled": db.query(ResearchSource).filter(ResearchSource.enabled.is_(True)).count(),
        "sources_error": error_sources,
        "reports_new_today": active.filter(ResearchReport.created_at >= day_start).count(),
        "reports_pending": active.filter(ResearchReport.download_status.in_(("pending", "error"))).count(),
        "ai_pending": active.filter(ResearchReport.ai_status.in_(("pending", "processing"))).count(),
        "ai_done": active.filter(ResearchReport.ai_status == "done").count(),
        "ai_approved": active.filter(ResearchReport.ai_approved.is_(True)).count(),
        "ai_error": active.filter(ResearchReport.ai_status == "error").count(),
        "reports_error": active.filter(ResearchReport.download_status == "error").count(),
        "hidden_reports": active.filter(ResearchReport.is_visible.is_(False)).count(),
        "running_jobs": running_jobs,
        "ai_cost_usd": round(float(ai_cost), 6),
        "ai_tokens_in": int(ai_tokens_in),
        "ai_tokens_out": int(ai_tokens_out),
        "config": get_config(db),
        "crawler_status": _crawler_status(db),
    }


def _crawler_status(db: Session) -> dict[str, Any]:
    last_job = db.query(ResearchJob).order_by(ResearchJob.id.desc()).first()
    last_success = (
        db.query(ResearchJob)
        .filter(ResearchJob.status == "success")
        .order_by(ResearchJob.id.desc())
        .first()
    )
    running = db.query(ResearchJob).filter(ResearchJob.status == "running").first()
    active = db.query(ResearchSource).filter(ResearchSource.last_status == "running").first()
    if running is not None:
        state = "running"
    elif last_job is not None and last_job.status == "error":
        state = "error"
    elif last_success is not None:
        state = "idle"
    else:
        state = "idle" if active is None else "running"
    return {
        "state": state,
        "last_job_id": last_job.id if last_job else None,
        "last_job_status": last_job.status if last_job else "",
        "last_job_at": _iso(last_job.created_at) if last_job else None,
        "last_success_at": _iso(last_success.finished_at or last_success.created_at) if last_success else None,
        "running_source": active.name if active else "",
    }


def source_options(db: Session) -> list[dict[str, Any]]:
    rows = db.query(ResearchSource).order_by(ResearchSource.sort_order, ResearchSource.name).all()
    counts = dict(
        db.query(ResearchReport.source_id, func.count(ResearchReport.id))
        .filter(ResearchReport.is_visible.is_(True), ResearchReport.ai_approved.is_(True),
                ResearchReport.deleted_at.is_(None))
        .group_by(ResearchReport.source_id)
        .all()
    )
    return [
        {
            "id": row.id,
            "code": row.code,
            "name": row.name,
            "short_name": row.short_name,
            "enabled": bool(row.enabled),
            "total_reports": int(counts.get(row.id, 0)),
            "logo_url": row.logo_url,
        }
        for row in rows
    ]


def symbol_options(db: Session, q: str | None = None, limit: int = 30) -> list[dict[str, Any]]:
    query = (
        db.query(ResearchReportSymbol.symbol, func.count(ResearchReportSymbol.id).label("total"))
        .join(ResearchReport, ResearchReport.id == ResearchReportSymbol.report_id)
        .filter(ResearchReport.is_visible.is_(True), ResearchReport.ai_approved.is_(True),
                ResearchReport.deleted_at.is_(None))
        .group_by(ResearchReportSymbol.symbol)
        .order_by(func.count(ResearchReportSymbol.id).desc(), ResearchReportSymbol.symbol.asc())
    )
    if q:
        query = query.filter(ResearchReportSymbol.symbol.like(f"{q.strip().upper()}%"))
    return [{"symbol": row[0], "count": int(row[1])} for row in query.limit(limit).all()]


def list_jobs(db: Session, *, status: str | None = None, job_type: str | None = None,
              source_id: int | None = None, limit: int = 50) -> list[dict[str, Any]]:
    query = db.query(ResearchJob)
    if status:
        query = query.filter(ResearchJob.status == status)
    if job_type:
        query = query.filter(ResearchJob.job_type == job_type)
    if source_id:
        query = query.filter(ResearchJob.source_id == source_id)
    return [job_to_dict(row) for row in query.order_by(ResearchJob.id.desc()).limit(limit).all()]


def list_logs(db: Session, *, level: str | None = None, stage: str | None = None,
              source_id: int | None = None, report_id: int | None = None,
              q: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    query = db.query(ResearchLog)
    if level:
        query = query.filter(ResearchLog.level == level)
    if stage:
        query = query.filter(ResearchLog.stage == stage)
    if source_id:
        query = query.filter(ResearchLog.source_id == source_id)
    if report_id:
        query = query.filter(ResearchLog.report_id == report_id)
    if q:
        query = query.filter(ResearchLog.message.like(f"%{q.strip()}%"))
    return [log_to_dict(row) for row in query.order_by(ResearchLog.id.desc()).limit(limit).all()]


def ai_overview(db: Session, limit: int = 50) -> dict[str, Any]:
    rows = (
        db.query(ResearchReport)
        .filter(
            or_(
                ResearchReport.ai_status.in_(("pending", "processing", "error")),
                ResearchReport.ai_approved.is_(False),
            )
        )
        .order_by(ResearchReport.id.desc())
        .limit(limit)
        .all()
    )
    return {
        "items": [report_to_dict(db, row, admin=True) for row in rows],
        "summary": {
            "pending": db.query(ResearchReport).filter(ResearchReport.ai_status == "pending").count(),
            "processing": db.query(ResearchReport).filter(ResearchReport.ai_status == "processing").count(),
            "done": db.query(ResearchReport).filter(ResearchReport.ai_status == "done").count(),
            "error": db.query(ResearchReport).filter(ResearchReport.ai_status == "error").count(),
            "approved": db.query(ResearchReport).filter(ResearchReport.ai_approved.is_(True)).count(),
            "cost_usd": round(float(db.query(func.coalesce(func.sum(ResearchReport.ai_cost_usd), 0.0)).scalar() or 0.0), 6),
            "tokens_in": int(db.query(func.coalesce(func.sum(ResearchReport.ai_tokens_in), 0)).scalar() or 0),
            "tokens_out": int(db.query(func.coalesce(func.sum(ResearchReport.ai_tokens_out), 0)).scalar() or 0),
        },
    }


def report_types() -> list[dict[str, str]]:
    return [{"key": key, "label": label} for key, label in REPORT_TYPES.items()]


def parse_symbols(value: Any) -> list[str]:
    """Nhận 'FPT,HPG' hoặc ['FPT','HPG'] → list mã sạch."""
    if value is None:
        return []
    if isinstance(value, str):
        raw = value.replace(";", ",").split(",")
    elif isinstance(value, (list, tuple, set)):
        raw = list(value)
    else:
        return []
    out: list[str] = []
    for item in raw:
        sym = str(item or "").strip().upper()
        if sym and sym.isalnum() and len(sym) <= 10 and sym not in out:
            out.append(sym)
    return out


def dump_json(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False)
