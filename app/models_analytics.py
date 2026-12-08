"""Model dữ liệu cho module VinaFintech Analytics.

Toàn bộ bảng đều có tiền tố ``analytics_`` và tách biệt hoàn toàn với các bảng
nghiệp vụ (users, news, stock...). Timestamp lưu theo **UTC** (naive, giống các
bảng hiện có); khi thống kê/aggregate mới quy đổi sang Asia/Ho_Chi_Minh.
"""
from datetime import date, datetime

from sqlalchemy import (
    Boolean,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base


class AnalyticsVisitor(Base):
    __tablename__ = "analytics_visitors"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    visitor_uuid: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    # anonymous | registered
    visitor_type: Mapped[str] = mapped_column(String(20), default="anonymous", nullable=False)
    first_seen_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, index=True)
    # granted | denied | unknown
    consent_status: Mapped[str] = mapped_column(String(20), default="unknown", nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class AnalyticsSession(Base):
    __tablename__ = "analytics_sessions"
    __table_args__ = (
        Index("ix_analytics_sessions_started_at", "started_at"),
        Index("ix_analytics_sessions_visitor_started", "visitor_id", "started_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    session_uuid: Mapped[str] = mapped_column(String(64), unique=True, nullable=False, index=True)
    visitor_id: Mapped[int] = mapped_column(ForeignKey("analytics_visitors.id"), nullable=False, index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    last_activity_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime, nullable=True)
    landing_page: Mapped[str] = mapped_column(String(500), default="")
    exit_page: Mapped[str] = mapped_column(String(500), default="")
    referrer: Mapped[str] = mapped_column(String(500), default="")
    traffic_source: Mapped[str] = mapped_column(String(40), default="direct")
    device_type: Mapped[str] = mapped_column(String(20), default="desktop")
    browser: Mapped[str] = mapped_column(String(40), default="")
    operating_system: Mapped[str] = mapped_column(String(40), default="")
    page_view_count: Mapped[int] = mapped_column(Integer, default=0)
    event_count: Mapped[int] = mapped_column(Integer, default=0)
    # Thời lượng phiên (giây) từ lúc bắt đầu tới hoạt động cuối — cập nhật dần.
    duration_seconds: Mapped[int] = mapped_column(Integer, default=0)
    engagement_duration_seconds: Mapped[int] = mapped_column(Integer, default=0)
    is_bounce: Mapped[bool] = mapped_column(Boolean, default=True)
    is_excluded: Mapped[bool] = mapped_column(Boolean, default=False, index=True)


class AnalyticsPageView(Base):
    __tablename__ = "analytics_page_views"
    __table_args__ = (
        Index("ix_analytics_pv_created_at", "created_at"),
        Index("ix_analytics_pv_path_created", "page_path", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_uuid: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    visitor_id: Mapped[int] = mapped_column(ForeignKey("analytics_visitors.id"), nullable=False, index=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("analytics_sessions.id"), nullable=False, index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    page_path: Mapped[str] = mapped_column(String(500), nullable=False)
    page_title: Mapped[str] = mapped_column(String(300), default="")
    referrer_domain: Mapped[str] = mapped_column(String(200), default="")
    traffic_source: Mapped[str] = mapped_column(String(40), default="direct")
    device_type: Mapped[str] = mapped_column(String(20), default="desktop")
    browser: Mapped[str] = mapped_column(String(40), default="")
    utm_source: Mapped[str] = mapped_column(String(120), default="")
    utm_medium: Mapped[str] = mapped_column(String(120), default="")
    utm_campaign: Mapped[str] = mapped_column(String(120), default="")
    engagement_seconds: Mapped[int] = mapped_column(Integer, default=0)
    is_excluded: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AnalyticsEvent(Base):
    __tablename__ = "analytics_events"
    __table_args__ = (
        Index("ix_analytics_events_name_created", "event_name", "created_at"),
        Index("ix_analytics_events_created_at", "created_at"),
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_uuid: Mapped[str] = mapped_column(String(64), unique=True, nullable=False)
    visitor_id: Mapped[int] = mapped_column(ForeignKey("analytics_visitors.id"), nullable=False, index=True)
    session_id: Mapped[int] = mapped_column(ForeignKey("analytics_sessions.id"), nullable=False, index=True)
    user_id: Mapped[int | None] = mapped_column(ForeignKey("users.id"), nullable=True, index=True)
    event_name: Mapped[str] = mapped_column(String(80), nullable=False)
    event_category: Mapped[str] = mapped_column(String(60), default="other")
    page_path: Mapped[str] = mapped_column(String(500), default="")
    # JSON string — không dùng JSONB để tương thích cả SQLite lẫn PostgreSQL cũ.
    properties: Mapped[str] = mapped_column(Text, default="{}")
    is_excluded: Mapped[bool] = mapped_column(Boolean, default=False, index=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)


class AnalyticsDailyStat(Base):
    __tablename__ = "analytics_daily_stats"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    stat_date: Mapped[date] = mapped_column(Date, unique=True, nullable=False, index=True)
    total_visitors: Mapped[int] = mapped_column(Integer, default=0)
    unique_visitors: Mapped[int] = mapped_column(Integer, default=0)
    new_visitors: Mapped[int] = mapped_column(Integer, default=0)
    returning_visitors: Mapped[int] = mapped_column(Integer, default=0)
    registered_users: Mapped[int] = mapped_column(Integer, default=0)
    anonymous_visitors: Mapped[int] = mapped_column(Integer, default=0)
    total_sessions: Mapped[int] = mapped_column(Integer, default=0)
    page_views: Mapped[int] = mapped_column(Integer, default=0)
    total_events: Mapped[int] = mapped_column(Integer, default=0)
    engaged_sessions: Mapped[int] = mapped_column(Integer, default=0)
    bounce_sessions: Mapped[int] = mapped_column(Integer, default=0)
    engagement_duration_seconds: Mapped[int] = mapped_column(Integer, default=0)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow, onupdate=datetime.utcnow)


class AnalyticsFeatureStat(Base):
    __tablename__ = "analytics_feature_stats"
    __table_args__ = (UniqueConstraint("stat_date", "feature_name", name="uq_analytics_feature_day"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    stat_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    feature_name: Mapped[str] = mapped_column(String(60), nullable=False)
    unique_visitors: Mapped[int] = mapped_column(Integer, default=0)
    unique_users: Mapped[int] = mapped_column(Integer, default=0)
    total_events: Mapped[int] = mapped_column(Integer, default=0)
    total_sessions: Mapped[int] = mapped_column(Integer, default=0)


class AnalyticsSourceStat(Base):
    __tablename__ = "analytics_source_stats"
    __table_args__ = (UniqueConstraint("stat_date", "source", name="uq_analytics_source_day"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    stat_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    source: Mapped[str] = mapped_column(String(40), nullable=False)
    visitors: Mapped[int] = mapped_column(Integer, default=0)
    new_visitors: Mapped[int] = mapped_column(Integer, default=0)
    sessions: Mapped[int] = mapped_column(Integer, default=0)
    page_views: Mapped[int] = mapped_column(Integer, default=0)


class AnalyticsDeviceStat(Base):
    __tablename__ = "analytics_device_stats"
    __table_args__ = (UniqueConstraint("stat_date", "dimension", "value", name="uq_analytics_device_day"),)

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    stat_date: Mapped[date] = mapped_column(Date, nullable=False, index=True)
    # device_type | browser | operating_system
    dimension: Mapped[str] = mapped_column(String(30), nullable=False)
    value: Mapped[str] = mapped_column(String(60), nullable=False)
    visitors: Mapped[int] = mapped_column(Integer, default=0)
    sessions: Mapped[int] = mapped_column(Integer, default=0)


class AnalyticsEventRegistry(Base):
    __tablename__ = "analytics_event_registry"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_name: Mapped[str] = mapped_column(String(80), unique=True, nullable=False, index=True)
    event_category: Mapped[str] = mapped_column(String(60), default="other", nullable=False)
    description: Mapped[str] = mapped_column(String(300), default="")
    is_enabled: Mapped[bool] = mapped_column(Boolean, default=True, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=datetime.utcnow)
