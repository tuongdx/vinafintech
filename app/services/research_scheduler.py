"""Lịch đồng bộ + hàng đợi tác vụ nền của Research Center.

Một worker thread DUY NHẤT xử lý tuần tự các job (tránh tranh chấp ghi trên SQLite và
tránh dồn tải khi Render free 512MB). Scheduler thread kiểm tra mỗi phút:

- Nguồn đến hạn → tạo job ``crawl`` (mặc định 2 giờ/lần; nguồn lỗi 6 giờ/lần).
- Có báo cáo chưa xử lý PDF → job ``process``.
- Có báo cáo chưa phân tích AI → job ``ai`` (chỉ khi bật AI + có API key).

KHÔNG chạy crawler/AI trong request HTTP: router chỉ tạo job rồi trả về ngay.
"""
from __future__ import annotations

import logging
import queue
import threading
import time
from datetime import datetime, timedelta

from sqlalchemy.orm import Session

from app.core.config import settings
from app.db import SessionLocal
from app.models import ResearchJob, ResearchReport, ResearchSource
from app.services import research_ai, research_crawler, research_service

logger = logging.getLogger("vinafintech.research.scheduler")

_JOB_QUEUE: "queue.Queue[int]" = queue.Queue()
_START_LOCK = threading.Lock()
_WORKER: threading.Thread | None = None
_SCHEDULER: threading.Thread | None = None


def _utcnow() -> datetime:
    return datetime.utcnow()


def _ensure_worker() -> None:
    global _WORKER
    with _START_LOCK:
        if _WORKER is not None and _WORKER.is_alive():
            return
        _WORKER = threading.Thread(target=_worker_loop, name="research-worker", daemon=True)
        _WORKER.start()


def _worker_loop() -> None:
    while True:
        job_id = _JOB_QUEUE.get()
        try:
            _run_job(job_id)
        except Exception:  # noqa: BLE001 — worker không bao giờ được chết
            logger.exception("Research job #%s thất bại ngoài dự kiến", job_id)
        finally:
            _JOB_QUEUE.task_done()


def enqueue_job(db: Session, *, job_type: str, source_id: int | None = None,
                report_id: int | None = None, triggered_by: str = "system") -> ResearchJob:
    """Tạo job + đưa vào hàng đợi (không chặn request)."""
    source = db.query(ResearchSource).filter(ResearchSource.id == source_id).first() if source_id else None
    job = ResearchJob(
        job_type=job_type,
        status="queued",
        source_id=source_id,
        source_name=source.name if source else "",
        report_id=report_id,
        triggered_by=(triggered_by or "system")[:255],
    )
    db.add(job)
    db.commit()
    db.refresh(job)
    _ensure_worker()
    _JOB_QUEUE.put(job.id)
    return job


def start_scheduler() -> None:
    """Khởi động worker + scheduler (idempotent). Gọi 1 lần lúc startup."""
    global _SCHEDULER
    _recover_stale_jobs()
    _ensure_worker()
    with _START_LOCK:
        if _SCHEDULER is not None and _SCHEDULER.is_alive():
            return
        _SCHEDULER = threading.Thread(target=_scheduler_loop, name="research-scheduler", daemon=True)
        _SCHEDULER.start()


def _recover_stale_jobs() -> None:
    """Job 'queued/running' còn sót sau khi restart không có worker xử lý → đánh dấu lỗi.

    Hàng đợi nằm trong RAM nên tiến trình cũ chết là mất; nếu giữ trạng thái 'running'
    thì UI hiển thị "đang chạy" mãi và scheduler coi nguồn đang bận → không bao giờ chạy lại.
    """
    try:
        with SessionLocal() as db:
            stale = db.query(ResearchJob).filter(ResearchJob.status.in_(("queued", "running"))).all()
            if not stale:
                return
            for job in stale:
                job.status = "error"
                job.finished_at = _utcnow()
                job.message = (job.message + "\nBị dừng do server khởi động lại.").strip()[:4000]
            for source in db.query(ResearchSource).filter(ResearchSource.last_status == "running").all():
                source.last_status = "idle"
            db.commit()
            logger.info("Đã dọn %d tác vụ Research Center còn sót sau restart", len(stale))
    except Exception:  # noqa: BLE001 — không chặn startup
        logger.warning("Không dọn được tác vụ Research Center còn sót", exc_info=False)


def _scheduler_loop() -> None:
    # Chờ instance ổn định sau boot (tránh dồn tải cùng lúc health-check/deploy).
    time.sleep(60)
    while True:
        try:
            tick()
        except Exception:  # noqa: BLE001
            logger.warning("Research scheduler tick lỗi", exc_info=False)
        time.sleep(60)


def _has_active_job(db: Session, job_type: str, source_id: int | None = None) -> bool:
    query = db.query(ResearchJob).filter(
        ResearchJob.status.in_(("queued", "running")),
        ResearchJob.job_type == job_type,
    )
    if source_id:
        query = query.filter(ResearchJob.source_id == source_id)
    return query.first() is not None


def tick() -> None:
    """Một vòng kiểm tra lịch (tách riêng để test)."""
    with SessionLocal() as db:
        config = research_service.get_config(db)
        if not config.get("auto_sync_enabled"):
            return
        now = _utcnow()
        sources = db.query(ResearchSource).filter(ResearchSource.enabled.is_(True)).order_by(
            ResearchSource.sort_order, ResearchSource.id
        ).all()
        created = 0
        for source in sources:
            if created >= 3:
                break
            if (source.crawler_type or "html").lower() == "manual":
                continue
            if _has_active_job(db, "crawl", source.id):
                continue
            interval = source.error_interval_minutes if source.last_status == "error" else source.sync_interval_minutes
            due_at = (source.last_sync_at or datetime(1970, 1, 1)) + timedelta(minutes=max(15, int(interval or 120)))
            if now < due_at:
                continue
            enqueue_job(db, job_type="crawl", source_id=source.id, triggered_by="scheduler")
            created += 1

        pending_reports = db.query(ResearchReport).filter(
            ResearchReport.download_status == "pending"
        ).count()
        if pending_reports and not _has_active_job(db, "process") and not _has_active_job(db, "crawl"):
            enqueue_job(db, job_type="process", triggered_by="scheduler")

        ai_pending = db.query(ResearchReport).filter(
            ResearchReport.ai_status == "pending",
            ResearchReport.download_status == "done",
        ).count()
        ai_ready = bool(config.get("ai_enabled")) and bool((settings.deepseek_api_key or "").strip())
        if ai_pending and ai_ready and not _has_active_job(db, "ai"):
            enqueue_job(db, job_type="ai", triggered_by="scheduler")


# ---------------------------------------------------------------------------
# Xử lý job
# ---------------------------------------------------------------------------


def _run_job(job_id: int) -> None:
    with SessionLocal() as db:
        job = db.query(ResearchJob).filter(ResearchJob.id == job_id).first()
        if job is None or job.status in ("success", "error"):
            return
        job.status = "running"
        job.started_at = _utcnow()
        db.commit()

        try:
            if job.job_type in ("crawl", "check"):
                _run_crawl(db, job, check_only=job.job_type == "check")
            elif job.job_type == "sync_all":
                _run_sync_all(db, job)
            elif job.job_type == "process":
                _run_process(db, job)
            elif job.job_type == "ai":
                _run_ai(db, job)
            else:
                raise ValueError(f"Loại tác vụ không hợp lệ: {job.job_type}")
            job.status = "success"
            job.finished_at = _utcnow()
            db.commit()
        except Exception as exc:  # noqa: BLE001
            db.rollback()
            job = db.query(ResearchJob).filter(ResearchJob.id == job_id).first()
            job.status = "error"
            job.message = (job.message + f"\n{exc}").strip()[:4000]
            job.finished_at = _utcnow()
            db.commit()
            research_crawler.add_log(
                db, stage="system", level="error",
                message=f"Tác vụ #{job.id} ({job.job_type}) lỗi: {exc}",
                source_id=job.source_id, job_id=job.id,
            )


def _run_crawl(db: Session, job: ResearchJob, *, check_only: bool = False) -> None:
    source = db.query(ResearchSource).filter(ResearchSource.id == job.source_id).first()
    if source is None:
        raise ValueError("Không tìm thấy nguồn báo cáo")
    source.last_status = "running"
    db.commit()
    started = time.perf_counter()
    try:
        if check_only:
            # Kiểm tra kết nối chỉ cần trang đầu — tránh duyệt hết phân trang.
            candidates = research_crawler.parse_listing(source, max_pages=1)
        else:
            known_urls = {
                row[0]
                for row in db.query(ResearchReport.url).filter(
                    ResearchReport.source_id == source.id
                ).all()
            }
            candidates = research_crawler.parse_listing(source, known_urls=known_urls)
        job.reports_found = len(candidates)
        db.commit()
        if check_only:
            job.message = f"Kết nối OK — tìm thấy {len(candidates)} liên kết báo cáo trên trang danh sách."
            source.last_status = "success"
            source.last_error = ""
            source.consecutive_failures = 0
            db.commit()
            research_crawler.add_log(
                db, stage="system",
                message=f"Kiểm tra nguồn {source.name}: OK ({len(candidates)} liên kết)",
                source_id=source.id, job_id=job.id,
                duration_ms=int((time.perf_counter() - started) * 1000),
            )
            return

        created = research_crawler.ingest_candidates(db, source, candidates, job_id=job.id)
        job.reports_new = len(created)
        db.commit()

        config = research_service.get_config(db)
        limit = int(config.get("max_reports_per_run") or 20)
        processed: list[ResearchReport] = []
        for report in created[:limit]:
            ok = research_crawler.process_report(db, report, job_id=job.id)
            fresh = db.query(ResearchReport).filter(ResearchReport.id == report.id).first()
            if fresh is None:  # báo cáo bị gộp do trùng nội dung
                continue
            if ok:
                processed.append(fresh)
            else:
                job.reports_failed += 1
                db.commit()

        if processed and config.get("ai_enabled") and (settings.deepseek_api_key or "").strip():
            max_ai = int(config.get("max_ai_per_run") or 5)
            done = 0
            for report in processed:
                if done >= max_ai:
                    break
                if _analyze_report(db, report, job):
                    done += 1
            job.ai_processed = done

        source.last_status = "success"
        source.last_sync_at = _utcnow()
        source.last_error = ""
        source.consecutive_failures = 0
        source.total_reports = db.query(ResearchReport).filter(ResearchReport.source_id == source.id).count()
        job.message = (
            f"{source.name}: {len(candidates)} liên kết, {len(created)} báo cáo mới, "
            f"{job.reports_failed} lỗi, AI xử lý {job.ai_processed}."
        )
        db.commit()
        research_crawler.add_log(
            db, stage="crawl", message=job.message, source_id=source.id, job_id=job.id,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
    except Exception as exc:
        db.rollback()
        source = db.query(ResearchSource).filter(ResearchSource.id == job.source_id).first()
        if source is not None:
            source.last_status = "error"
            source.last_sync_at = _utcnow()
            source.consecutive_failures = int(source.consecutive_failures or 0) + 1
            source.last_error = str(exc)[:2000]
            db.commit()
        research_crawler.add_log(
            db, stage="crawl", level="error", message=f"Nguồn {job.source_name}: {exc}",
            source_id=job.source_id, job_id=job.id,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
        raise


def _run_sync_all(db: Session, job: ResearchJob) -> None:
    sources = db.query(ResearchSource).filter(ResearchSource.enabled.is_(True)).order_by(
        ResearchSource.sort_order, ResearchSource.id
    ).all()
    if not sources:
        job.message = "Không có nguồn nào đang bật."
        return
    parts: list[str] = []
    for source in sources:
        sub = ResearchJob(
            job_type="crawl", status="queued", source_id=source.id, source_name=source.name,
            triggered_by=job.triggered_by or "sync_all",
        )
        db.add(sub)
        db.commit()
        db.refresh(sub)
        try:
            _run_crawl(db, sub, check_only=False)
            sub.status = "success"
            sub.finished_at = _utcnow()
            db.commit()
            parts.append(f"{source.name}: +{sub.reports_new}")
        except Exception as exc:  # noqa: BLE001 — 1 nguồn lỗi không chặn nguồn khác
            sub.status = "error"
            sub.finished_at = _utcnow()
            sub.message = str(exc)[:1000]
            db.commit()
            parts.append(f"{source.name}: lỗi")
        job.reports_found += sub.reports_found
        job.reports_new += sub.reports_new
        job.reports_failed += sub.reports_failed
        job.ai_processed += sub.ai_processed
        db.commit()
    job.message = "Đồng bộ tất cả nguồn — " + "; ".join(parts)


def _run_process(db: Session, job: ResearchJob) -> None:
    config = research_service.get_config(db)
    limit = int(config.get("max_reports_per_run") or 20)
    rows = (
        db.query(ResearchReport)
        .filter(ResearchReport.download_status == "pending")
        .order_by(ResearchReport.id.asc())
        .limit(limit)
        .all()
    )
    job.reports_found = len(rows)
    db.commit()
    processed: list[ResearchReport] = []
    for report in rows:
        if research_crawler.process_report(db, report, job_id=job.id):
            fresh = db.query(ResearchReport).filter(ResearchReport.id == report.id).first()
            if fresh is not None:
                processed.append(fresh)
        else:
            job.reports_failed += 1
    job.reports_new = len(processed)
    db.commit()

    if processed and config.get("ai_enabled") and (settings.deepseek_api_key or "").strip():
        max_ai = int(config.get("max_ai_per_run") or 5)
        done = 0
        for report in processed:
            if done >= max_ai:
                break
            if _analyze_report(db, report, job):
                done += 1
        job.ai_processed = done
    job.message = f"Xử lý {len(processed)}/{len(rows)} báo cáo, lỗi {job.reports_failed}."
    db.commit()


def _run_ai(db: Session, job: ResearchJob) -> None:
    config = research_service.get_config(db)
    if not config.get("ai_enabled"):
        job.message = "AI đang tắt trong cấu hình."
        return
    if not (settings.deepseek_api_key or "").strip():
        job.message = "Chưa cấu hình DEEPSEEK_API_KEY — không thể phân tích AI."
        return
    limit = max(1, int(config.get("max_ai_per_run") or 5))
    query = db.query(ResearchReport).filter(
        ResearchReport.download_status == "done",
        ResearchReport.ai_status == "pending",
    )
    if job.report_id:
        query = query.filter(ResearchReport.id == job.report_id)
    rows = query.order_by(ResearchReport.id.asc()).limit(limit).all()
    done = 0
    for report in rows:
        if _analyze_report(db, report, job):
            done += 1
    job.ai_processed = done
    job.message = f"Đã phân tích AI {done}/{len(rows)} báo cáo."
    db.commit()


def _analyze_report(db: Session, report: ResearchReport, job: ResearchJob) -> bool:
    if not (report.content_text or "").strip():
        return False
    report.ai_status = "processing"
    db.commit()
    started = time.perf_counter()
    try:
        symbols = research_crawler.get_report_symbols(db, report.id)
        result = research_ai.analyze_text(
            title=report.title,
            source_name=report.source_name,
            published=report.published_at.date().isoformat() if report.published_at else "",
            symbols=symbols,
            content=report.content_text,
        )
        report.ai_summary = result["summary"]
        report.ai_thesis = result["thesis"]
        report.ai_growth_drivers = result["growth_drivers"]
        report.ai_business_results = result["business_results"]
        report.ai_forecast = result["forecast"]
        report.ai_valuation = result["valuation"]
        report.ai_risks = result["risks"]
        report.ai_conclusion = result["conclusion"]
        report.ai_recommendation = result["recommendation"]
        report.ai_target_price = result["target_price"]
        report.ai_model = result["model"]
        report.ai_tokens_in = result["tokens_in"]
        report.ai_tokens_out = result["tokens_out"]
        report.ai_cost_usd = result["cost_usd"]
        report.ai_error = ""
        report.ai_status = "done"
        report.ai_updated_at = _utcnow()
        report.ai_approved = False  # admin phải duyệt lại sau mỗi lần phân tích

        if not report.analyst and result["analyst"]:
            report.analyst = result["analyst"]
        if not report.recommendation and result["recommendation"]:
            report.recommendation = result["recommendation"]
        if report.target_price is None and result["target_price"]:
            report.target_price = result["target_price"]
        if result["symbols"] and not symbols:
            research_crawler.set_report_symbols(db, report, result["symbols"])
        if result["report_type"] in research_crawler.REPORT_TYPES:
            report.report_type = result["report_type"]
        db.commit()
        research_crawler.add_log(
            db, stage="ai", message=f"AI phân tích xong: {report.title}",
            source_id=report.source_id, report_id=report.id, job_id=job.id,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
        return True
    except research_ai.AiNotConfiguredError as exc:
        db.rollback()
        report = db.query(ResearchReport).filter(ResearchReport.id == report.id).first()
        if report is None:
            return False
        report.ai_status = "skipped"
        report.ai_error = str(exc)[:1000]
        db.commit()
        research_crawler.add_log(
            db, stage="ai", level="warning", message=f"Bỏ qua AI: {exc}",
            source_id=report.source_id, report_id=report.id, job_id=job.id,
        )
        return False
    except Exception as exc:  # noqa: BLE001
        db.rollback()
        report = db.query(ResearchReport).filter(ResearchReport.id == report.id).first()
        if report is None:
            return False
        report.ai_status = "error"
        report.ai_error = str(exc)[:2000]
        db.commit()
        research_crawler.add_log(
            db, stage="ai", level="error", message=f"AI lỗi ở báo cáo #{report.id}: {exc}",
            source_id=report.source_id, report_id=report.id, job_id=job.id,
            duration_ms=int((time.perf_counter() - started) * 1000),
        )
        return False
