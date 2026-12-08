"""Migration bảng cho module VinaFintech Analytics.

Tạo các bảng ``analytics_*`` (idempotent — bảng đã có sẽ bỏ qua) và seed Event
Registry. Rollback: xoá các bảng theo thứ tự phụ thuộc.

    python scripts/migrate_analytics.py            # upgrade
    python scripts/migrate_analytics.py --down     # rollback

Lưu ý: app cũng tự gọi ``ensure_schema()`` lúc startup (SQLAlchemy create_all)
nên bảng sẽ được tạo tự động khi deploy. Script này dùng khi muốn chạy migration
tay (CI, kiểm tra trước khi deploy) hoặc rollback.
"""
import argparse
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:  # noqa: BLE001
    pass

from app.db import Base, SessionLocal, engine  # noqa: E402
from app.models_analytics import (  # noqa: E402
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
from app.services.analytics import tracking  # noqa: E402

TABLES = [
    AnalyticsVisitor.__table__,
    AnalyticsSession.__table__,
    AnalyticsPageView.__table__,
    AnalyticsEvent.__table__,
    AnalyticsDailyStat.__table__,
    AnalyticsFeatureStat.__table__,
    AnalyticsSourceStat.__table__,
    AnalyticsDeviceStat.__table__,
    AnalyticsEventRegistry.__table__,
]


def upgrade() -> None:
    Base.metadata.create_all(bind=engine, tables=TABLES)
    db = SessionLocal()
    try:
        tracking.ensure_registry(db)
    finally:
        db.close()
    print(f"OK: tạo {len(TABLES)} bảng Analytics + seed event registry.")


def downgrade() -> None:
    # Xoá theo thứ tự ngược (bảng con trước bảng cha).
    for table in reversed(TABLES):
        table.drop(bind=engine, checkfirst=True)
    print(f"OK: đã xoá {len(TABLES)} bảng Analytics.")


def main() -> int:
    parser = argparse.ArgumentParser(description="Migration VinaFintech Analytics")
    parser.add_argument("--down", action="store_true", help="Rollback: xoá các bảng analytics_*")
    args = parser.parse_args()
    print(f"Database: {os.environ.get('DATABASE_URL', '(mặc định trong .env)')}")
    if args.down:
        downgrade()
    else:
        upgrade()
    return 0


if __name__ == "__main__":
    sys.exit(main())
