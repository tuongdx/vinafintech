"""Migration cho VinaFintech Research Center (menu "Báo cáo phân tích").

Tạo 6 bảng mới (KHÔNG sửa bảng cũ, KHÔNG đụng dữ liệu hiện có):

- research_sources           — Source Registry (công ty chứng khoán)
- research_reports           — báo cáo + nội dung trích xuất + kết quả AI
- research_report_symbols    — mã cổ phiếu của từng báo cáo
- research_jobs              — tác vụ nền (crawl / xử lý PDF / AI)
- research_logs              — nhật ký crawler / PDF / OCR / AI / lỗi
- research_report_blocklist  — chặn crawler thu thập lại báo cáo đã xoá vĩnh viễn

Cách dùng:
    python scripts/migrate_research_center.py            # tạo bảng + seed nguồn
    python scripts/migrate_research_center.py --down     # rollback: xoá 6 bảng mới

Lưu ý: app tự gọi ``ensure_schema()`` lúc startup nên bảng cũng được tạo tự động.
Script này dùng khi cần chạy migration tường minh (CI/CD, PostgreSQL).
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.db import Base, SessionLocal, engine  # noqa: E402
from app.models import (  # noqa: E402,F401 — import để đăng ký metadata
    ResearchJob,
    ResearchLog,
    ResearchReport,
    ResearchReportBlocklist,
    ResearchReportSymbol,
    ResearchSource,
)
from app.services import research_service  # noqa: E402

TABLES = (
    ResearchLog.__table__,
    ResearchJob.__table__,
    ResearchReportSymbol.__table__,
    ResearchReport.__table__,
    ResearchReportBlocklist.__table__,
    ResearchSource.__table__,
)


def upgrade() -> None:
    Base.metadata.create_all(bind=engine, tables=TABLES)
    with SessionLocal() as db:
        research_service.ensure_seed_sources(db)
    print("✅ Đã tạo bảng Research Center + seed nguồn báo cáo.")


def downgrade() -> None:
    Base.metadata.drop_all(bind=engine, tables=TABLES)
    print("↩️  Đã xoá 5 bảng Research Center (dữ liệu báo cáo đã thu thập cũng bị xoá).")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Migration VinaFintech Research Center")
    parser.add_argument("--down", action="store_true", help="Rollback: xoá các bảng mới")
    args = parser.parse_args()
    if args.down:
        downgrade()
    else:
        upgrade()
