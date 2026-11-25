"""Slug URL thân thiện SEO cho báo cáo phân tích (Research Center).

URL chi tiết: ``/BaoCaoPhanTich/{slug}`` — slug lấy từ tiêu đề báo cáo. Nếu tiêu đề
trùng nhau, các báo cáo sau được đánh số tăng dần: ``-2``, ``-3``, ...
"""
from __future__ import annotations

import re
import unicodedata

from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.models import ResearchReport

MAX_SLUG_LENGTH = 90
_NON_ALNUM = re.compile(r"[^a-z0-9]+")


def slugify(value: str, *, max_length: int = MAX_SLUG_LENGTH) -> str:
    """Chuẩn hoá tiêu đề tiếng Việt thành slug ASCII: 'Cập nhật VNM – MUA' → 'cap-nhat-vnm-mua'."""
    text = unicodedata.normalize("NFD", str(value or ""))
    text = "".join(ch for ch in text if unicodedata.category(ch) != "Mn")
    text = text.replace("đ", "d").replace("Đ", "d").lower()
    text = _NON_ALNUM.sub("-", text).strip("-")
    if len(text) > max_length:
        text = text[:max_length].rstrip("-")
    if not text:
        text = "bao-cao-phan-tich"
    # Slug toàn số sẽ trùng dạng URL theo id → luôn thêm tiền tố.
    if text.isdigit():
        text = f"bao-cao-{text}"
    return text


def build_unique_slug(db: Session, title: str, *, exclude_id: int | None = None) -> str:
    """Slug chưa dùng cho tiêu đề này (thêm hậu tố -2, -3, ... nếu đã tồn tại)."""
    base = slugify(title)
    rows = (
        db.query(ResearchReport.id, ResearchReport.slug)
        .filter(ResearchReport.slug.like(f"{base}%"))
        .all()
    )
    taken = {slug for report_id, slug in rows if slug and report_id != exclude_id}
    if base not in taken:
        return base
    index = 2
    while f"{base}-{index}" in taken:
        index += 1
    return f"{base}-{index}"


def ensure_report_slug(db: Session, report: ResearchReport) -> bool:
    """Sinh slug cho báo cáo cũ chưa có. Trả True nếu vừa cập nhật."""
    if (report.slug or "").strip():
        return False
    report.slug = build_unique_slug(db, report.title or "", exclude_id=report.id)
    return True


def backfill_report_slugs(db: Session, *, commit: bool = True) -> int:
    """Bổ sung slug cho toàn bộ báo cáo đã có (chạy lúc startup)."""
    rows = (
        db.query(ResearchReport)
        .filter(or_(ResearchReport.slug.is_(None), ResearchReport.slug == ""))
        .order_by(ResearchReport.id.asc())
        .all()
    )
    if not rows:
        return 0
    # Giữ slug đã có trong 1 tập để tránh trùng khi sinh hàng loạt.
    taken = {slug for (slug,) in db.query(ResearchReport.slug).all() if slug}
    updated = 0
    for row in rows:
        base = slugify(row.title or "")
        slug = base
        if slug in taken:
            index = 2
            while f"{base}-{index}" in taken:
                index += 1
            slug = f"{base}-{index}"
        row.slug = slug
        taken.add(slug)
        updated += 1
    if commit:
        db.commit()
    return updated
