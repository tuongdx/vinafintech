"""Dịch vụ ghi nhận traffic cho VinaFintech Analytics.

Luồng xử lý 1 request tracking:

1. Kiểm tra consent / DNT / bật-tắt tracking / bot / traffic nội bộ.
2. Xác định visitor (cookie first-party ``vnf_vid``) và session (``vnf_sid``,
   hết hạn sau ``session_timeout_minutes`` không hoạt động).
3. Ghi page view / event với ``event_uuid`` duy nhất (chống trùng) và
   properties đã lọc theo allowlist.
"""
from __future__ import annotations

import json
import re
import threading
import time
import uuid
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from urllib.parse import urlparse

from fastapi import Request, Response
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models import User
from app.models_analytics import (
    AnalyticsEvent,
    AnalyticsEventRegistry,
    AnalyticsPageView,
    AnalyticsSession,
    AnalyticsVisitor,
)
from app.services.analytics import settings as analytics_settings
from app.services.analytics.settings import AnalyticsConfig

COOKIE_VISITOR = "vnf_vid"
COOKIE_SESSION = "vnf_sid"
COOKIE_CONSENT = "vnf_consent"

ADMIN_ROLES = {"super-admin", "admin", "content-manager", "editor", "support"}
SENSITIVE_PAGE_MARKERS = ("password", "token", "secret", "email=", "access_token", "refresh_token")

MAX_PROPERTY_COUNT = 12
MAX_PROPERTY_VALUE_LEN = 120
MAX_PROPERTIES_JSON = 2000
MAX_EVENT_NAME_LEN = 64
MAX_REGISTRY_EVENTS = 300
PAGE_VIEW_DEDUPE_SECONDS = 2
MAX_ENGAGEMENT_STEP_SECONDS = 300

_EVENT_NAME_RE = re.compile(r"^[a-z][a-z0-9_]{1,%d}$" % (MAX_EVENT_NAME_LEN - 1))

# Properties được phép ghi nhận (allowlist). Key lạ bị loại bỏ.
ALLOWED_EVENT_PROPERTIES = frozenset(
    {
        "stock_symbol",
        "symbol",
        "search_type",
        "query_length",
        "result_count",
        "timeframe",
        "indicator_count",
        "indicator",
        "chart_type",
        "article_id",
        "category_id",
        "category",
        "tag",
        "reading_duration_seconds",
        "signal_type",
        "signal_id",
        "filter",
        "page_size",
        "page_index",
        "action",
        "section",
        "tab",
        "metric",
        "value_type",
        "source",
        "destination",
        "feature",
        "compare_symbol",
        "watchlist_size",
    }
)

CATEGORIES = {
    "news",
    "stock",
    "technical_analysis",
    "fundamental_analysis",
    "signal",
    "user",
    "search",
    "system",
    "other",
}

# Danh sách event mặc định của sản phẩm (seed 1 lần, idempotent).
DEFAULT_EVENTS: list[tuple[str, str, str]] = [
    ("news_list_view", "news", "Xem danh sách tin tức"),
    ("news_read", "news", "Đọc chi tiết bài viết"),
    ("news_search", "news", "Tìm kiếm tin tức"),
    ("news_category_filter", "news", "Lọc tin theo danh mục"),
    ("news_tag_click", "news", "Bấm tag bài viết"),
    ("news_share", "news", "Chia sẻ bài viết"),
    ("stock_search", "stock", "Tìm kiếm cổ phiếu"),
    ("stock_detail_view", "stock", "Xem chi tiết cổ phiếu"),
    ("stock_compare", "stock", "So sánh cổ phiếu"),
    ("stock_add_to_watchlist", "stock", "Thêm cổ phiếu vào danh mục theo dõi"),
    ("stock_remove_from_watchlist", "stock", "Bỏ cổ phiếu khỏi danh mục theo dõi"),
    ("technical_analysis", "technical_analysis", "Sử dụng phân tích kỹ thuật"),
    ("technical_indicator_select", "technical_analysis", "Chọn chỉ báo kỹ thuật"),
    ("technical_chart_view", "technical_analysis", "Xem biểu đồ kỹ thuật"),
    ("chart_interaction", "technical_analysis", "Tương tác trên biểu đồ"),
    ("chart_timeframe_change", "technical_analysis", "Đổi khung thời gian biểu đồ"),
    ("fundamental_analysis", "fundamental_analysis", "Sử dụng phân tích cơ bản"),
    ("financial_statement_view", "fundamental_analysis", "Xem báo cáo tài chính"),
    ("financial_ratio_view", "fundamental_analysis", "Xem chỉ số tài chính"),
    ("valuation_view", "fundamental_analysis", "Xem định giá"),
    ("signal_page_view", "signal", "Xem trang tín hiệu"),
    ("signal_view", "signal", "Xem một tín hiệu"),
    ("signal_filter", "signal", "Lọc tín hiệu"),
    ("signal_detail_view", "signal", "Xem chi tiết tín hiệu"),
    ("user_register", "user", "Đăng ký tài khoản"),
    ("user_login", "user", "Đăng nhập"),
    ("user_logout", "user", "Đăng xuất"),
    ("watchlist_add", "user", "Thêm vào danh mục theo dõi"),
    ("watchlist_remove", "user", "Xoá khỏi danh mục theo dõi"),
    ("site_search", "search", "Tìm kiếm trong website"),
    ("search_result_click", "search", "Bấm kết quả tìm kiếm"),
]

_BOT_RE = re.compile(
    r"(bot|crawl|spider|slurp|bingpreview|googlebot|baidu|yandex|duckduck|semrush|ahrefs|"
    r"headless|lighthouse|pingdom|uptime|monitor|facebookexternalhit|embedly|preview|"
    r"curl/|wget|python-requests|python-httpx|axios|node-fetch|go-http-client|scrapy)",
    re.IGNORECASE,
)
_MOBILE_RE = re.compile(r"(mobi|android|iphone|ipod|windows phone|blackberry|opera mini)", re.IGNORECASE)
_TABLET_RE = re.compile(r"(ipad|tablet|playbook|silk|kindle)", re.IGNORECASE)

_SEARCH_REFERRERS = (
    "google.",
    "bing.",
    "yahoo.",
    "duckduckgo.",
    "coccoc.",
    "baidu.",
    "yandex.",
    "ecosia.",
)
_SOCIAL_REFERRERS = (
    "facebook.",
    "fb.",
    "instagram.",
    "tiktok.",
    "zalo.",
    "x.com",
    "twitter.",
    "linkedin.",
    "youtube.",
    "pinterest.",
    "reddit.",
    "threads.",
)


class EventRejected(ValueError):
    """Event không hợp lệ / bị tắt — router trả 400 (không ghi dữ liệu)."""


@dataclass
class TrackOutcome:
    recorded: bool
    reason: str = ""
    visitor_uuid: str = ""
    session_uuid: str = ""
    session_timeout_minutes: int = 30
    cookies: dict[str, str] = field(default_factory=dict)


# ============================================================
# Rate limiting (in-memory, theo IP — đủ cho 1 instance Render)
# ============================================================
_rate_lock = threading.Lock()
_rate_buckets: dict[str, list[float]] = defaultdict(list)


def is_rate_limited(key: str, limit_per_min: int, now: float | None = None) -> bool:
    now = now if now is not None else time.time()
    with _rate_lock:
        bucket = _rate_buckets[key]
        cutoff = now - 60
        bucket[:] = [ts for ts in bucket if ts > cutoff]
        if len(bucket) >= limit_per_min:
            return True
        bucket.append(now)
        if len(_rate_buckets) > 5000:
            for stale in [k for k, v in _rate_buckets.items() if not v][:1000]:
                _rate_buckets.pop(stale, None)
        return False


def client_ip(request: Request) -> str:
    forwarded = request.headers.get("x-forwarded-for") or ""
    if forwarded:
        return forwarded.split(",")[0].strip()
    return request.client.host if request.client else ""


# ============================================================
# Phân tích User-Agent / nguồn truy cập (không dùng thư viện ngoài)
# ============================================================
def is_bot(user_agent: str) -> bool:
    return bool(_BOT_RE.search(user_agent or ""))


def parse_user_agent(user_agent: str) -> tuple[str, str, str]:
    """Trả (device_type, browser, operating_system)."""
    ua = user_agent or ""
    if _TABLET_RE.search(ua):
        device = "tablet"
    elif _MOBILE_RE.search(ua):
        device = "mobile"
    else:
        device = "desktop"

    if re.search(r"edg/|edge/", ua, re.IGNORECASE):
        browser = "Edge"
    elif re.search(r"opr/|opera", ua, re.IGNORECASE):
        browser = "Opera"
    elif re.search(r"samsungbrowser", ua, re.IGNORECASE):
        browser = "Samsung Internet"
    elif re.search(r"firefox|fxios", ua, re.IGNORECASE):
        browser = "Firefox"
    elif re.search(r"chrome|crios|chromium", ua, re.IGNORECASE):
        browser = "Chrome"
    elif re.search(r"safari", ua, re.IGNORECASE):
        browser = "Safari"
    else:
        browser = "Other"

    if re.search(r"windows", ua, re.IGNORECASE):
        os_name = "Windows"
    elif re.search(r"android", ua, re.IGNORECASE):
        os_name = "Android"
    elif re.search(r"iphone|ipad|ipod", ua, re.IGNORECASE):
        os_name = "iOS"
    elif re.search(r"mac os|macintosh", ua, re.IGNORECASE):
        os_name = "macOS"
    elif re.search(r"linux", ua, re.IGNORECASE):
        os_name = "Linux"
    else:
        os_name = "Other"
    return device, browser, os_name


def referrer_domain(referrer: str) -> str:
    if not referrer:
        return ""
    try:
        host = (urlparse(referrer).hostname or "").lower()
    except ValueError:
        return ""
    return host[:200]


def sanitize_referrer(referrer: str) -> str:
    """Bỏ query string/fragment — không lưu token/email nằm trong URL giới thiệu."""
    value = str(referrer or "").strip()
    if not value:
        return ""
    try:
        parsed = urlparse(value)
        if parsed.scheme and parsed.netloc:
            return f"{parsed.scheme}://{parsed.netloc}{parsed.path}"[:500]
    except ValueError:
        pass
    return value.split("?", 1)[0].split("#", 1)[0][:500]


def classify_source(referrer: str, utm_source: str, utm_medium: str, own_hosts: tuple[str, ...] = ()) -> str:
    """direct | organic_search | social | referral | email | paid_search | other."""
    medium = (utm_medium or "").strip().lower()
    source = (utm_source or "").strip().lower()
    if medium or source:
        if any(token in medium for token in ("cpc", "ppc", "paid", "sem", "ads")):
            return "paid_search"
        if "email" in medium or "newsletter" in medium:
            return "email"
        if "social" in medium or "social" in source:
            return "social"
        if medium in {"organic", "seo"}:
            return "organic_search"
        return "other"

    host = referrer_domain(referrer)
    if not host:
        return "direct"
    if any(host == own or host.endswith("." + own) for own in own_hosts if own):
        return "direct"
    if any(token in host for token in _SEARCH_REFERRERS):
        return "organic_search"
    if any(token in host for token in _SOCIAL_REFERRERS):
        return "social"
    return "referral"


def sanitize_page_path(raw_path: str) -> str:
    """Bỏ query string/fragment (không lưu token, email…) — chỉ giữ path hợp lệ."""
    path = str(raw_path or "").strip()
    if not path:
        return "/"
    path = path.split("#", 1)[0].split("?", 1)[0]
    if not path.startswith("/"):
        path = "/" + path
    if ".." in path or any(marker in path.lower() for marker in SENSITIVE_PAGE_MARKERS):
        return "/"
    return path[:500]


def _clean_properties(raw: dict | None) -> str:
    if not raw or not isinstance(raw, dict):
        return "{}"
    cleaned: dict[str, object] = {}
    for key, value in list(raw.items())[:MAX_PROPERTY_COUNT]:
        key = str(key).strip().lower()
        if key not in ALLOWED_EVENT_PROPERTIES:
            continue
        if isinstance(value, bool):
            cleaned[key] = value
        elif isinstance(value, (int, float)):
            cleaned[key] = value
        else:
            text = str(value).strip()
            if text:
                cleaned[key] = text[:MAX_PROPERTY_VALUE_LEN]
    payload = json.dumps(cleaned, ensure_ascii=False, separators=(",", ":"))
    if len(payload) > MAX_PROPERTIES_JSON:
        return "{}"
    return payload


def _valid_event_uuid(raw: str | None) -> str:
    if raw:
        try:
            return str(uuid.UUID(str(raw)))
        except (ValueError, TypeError, AttributeError):
            pass
    return str(uuid.uuid4())


# ============================================================
# Event registry
# ============================================================
def ensure_registry(db: Session) -> None:
    existing = {name for (name,) in db.query(AnalyticsEventRegistry.event_name).all()}
    missing = [
        AnalyticsEventRegistry(event_name=name, event_category=category, description=desc, is_enabled=True)
        for name, category, desc in DEFAULT_EVENTS
        if name not in existing
    ]
    if missing:
        db.add_all(missing)
        db.commit()


def is_valid_event_name(name: str) -> bool:
    return bool(_EVENT_NAME_RE.match(str(name or "").strip().lower()))


def resolve_event(db: Session, event_name: str, category_hint: str | None) -> tuple[str, str]:
    name = str(event_name or "").strip().lower()
    if not _EVENT_NAME_RE.match(name):
        raise EventRejected("Tên event không hợp lệ.")
    row = db.query(AnalyticsEventRegistry).filter(AnalyticsEventRegistry.event_name == name).first()
    if row is not None:
        if not row.is_enabled:
            raise EventRejected("Event đang bị tắt.")
        return name, row.event_category
    # Dynamic registry: event mới hợp lệ được tự đăng ký (giới hạn tổng số).
    total = db.query(AnalyticsEventRegistry.id).count()
    if total >= MAX_REGISTRY_EVENTS:
        raise EventRejected("Event chưa được đăng ký.")
    category = category_hint if category_hint in CATEGORIES else "other"
    db.add(AnalyticsEventRegistry(event_name=name, event_category=category, description="Tự đăng ký", is_enabled=True))
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        row = db.query(AnalyticsEventRegistry).filter(AnalyticsEventRegistry.event_name == name).first()
        if row is None:
            raise EventRejected("Không thể đăng ký event.") from None
        category = row.event_category
    return name, category


# ============================================================
# Identity: visitor + session
# ============================================================
def _consent_allows(request: Request, cfg: AnalyticsConfig) -> bool:
    if (request.headers.get("dnt") or "").strip() == "1":
        return False
    if (request.headers.get("sec-gpc") or "").strip() == "1":
        return False
    consent = (request.cookies.get(COOKIE_CONSENT) or "").strip().lower()
    if consent == "denied":
        return False
    if cfg.consent_required and consent != "granted":
        return False
    return True


def _is_internal(cfg: AnalyticsConfig, ip: str) -> bool:
    return bool(ip) and any(ip == prefix or ip.startswith(prefix) for prefix in cfg.exclude_internal_ips)


def _should_exclude(request: Request, user: User | None, cfg: AnalyticsConfig) -> tuple[bool, str]:
    ua = request.headers.get("user-agent", "")
    if cfg.bot_filter_enabled and is_bot(ua):
        return True, "bot"
    if user is not None and cfg.exclude_admin and str(getattr(user.role, "value", user.role)) in ADMIN_ROLES:
        return True, "admin"
    if _is_internal(cfg, client_ip(request)):
        return True, "internal"
    return False, ""


def _cookies(visitor_uuid: str, session_uuid: str, timeout_minutes: int, secure: bool) -> dict[str, str]:
    return {
        COOKIE_VISITOR: visitor_uuid,
        COOKIE_SESSION: session_uuid,
        "_timeout": str(timeout_minutes),
        "_secure": "1" if secure else "0",
    }


def apply_cookies(response: Response, outcome: TrackOutcome) -> None:
    if not outcome.cookies:
        return
    secure = outcome.cookies.get("_secure") == "1"
    timeout = int(outcome.cookies.get("_timeout", "30"))
    response.set_cookie(
        COOKIE_VISITOR,
        outcome.cookies[COOKIE_VISITOR],
        max_age=60 * 60 * 24 * 365,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )
    response.set_cookie(
        COOKIE_SESSION,
        outcome.cookies[COOKIE_SESSION],
        max_age=timeout * 60,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )


def _get_visitor(db: Session, request: Request, user: User | None, now: datetime, consent: str) -> AnalyticsVisitor:
    raw_id = (request.cookies.get(COOKIE_VISITOR) or "").strip()
    visitor = None
    if raw_id:
        visitor = db.query(AnalyticsVisitor).filter(AnalyticsVisitor.visitor_uuid == raw_id).first()
    if visitor is None:
        visitor = AnalyticsVisitor(
            visitor_uuid=str(uuid.uuid4()),
            first_seen_at=now,
            last_seen_at=now,
            consent_status=consent,
        )
        db.add(visitor)
        db.flush()
    visitor.last_seen_at = now
    visitor.updated_at = now
    if consent:
        visitor.consent_status = consent
    if user is not None:
        visitor.user_id = user.id
        visitor.visitor_type = "registered"
    elif visitor.visitor_type != "registered":
        visitor.visitor_type = "anonymous"
    return visitor


def _get_session(db: Session, request: Request, visitor: AnalyticsVisitor, user: User | None, now: datetime,
                 cfg: AnalyticsConfig, *, page_path: str, referrer: str, source: str,
                 device: str, browser: str, operating_system: str) -> AnalyticsSession:
    timeout = timedelta(minutes=cfg.session_timeout_minutes)
    raw_id = (request.cookies.get(COOKIE_SESSION) or "").strip()
    session = None
    if raw_id:
        session = (
            db.query(AnalyticsSession)
            .filter(AnalyticsSession.session_uuid == raw_id, AnalyticsSession.visitor_id == visitor.id)
            .first()
        )
    if session is not None and session.last_activity_at < now - timeout:
        session.ended_at = session.last_activity_at
        session.is_bounce = not (
            int(session.page_view_count or 0) >= cfg.engaged_min_pageviews
            or int(session.engagement_duration_seconds or 0) >= cfg.engaged_min_seconds
        )
        session = None
    if session is None:
        session = AnalyticsSession(
            session_uuid=str(uuid.uuid4()),
            visitor_id=visitor.id,
            user_id=visitor.user_id,
            started_at=now,
            last_activity_at=now,
            landing_page=page_path,
            exit_page=page_path,
            referrer=referrer[:500],
            traffic_source=source,
            device_type=device,
            browser=browser,
            operating_system=operating_system,
        )
        db.add(session)
        db.flush()
    else:
        session.last_activity_at = now
        session.exit_page = page_path or session.exit_page
        if user is not None and session.user_id is None:
            session.user_id = user.id
    session.duration_seconds = max(0, int((now - session.started_at).total_seconds()))
    return session


def _is_duplicate(db: Session, event_uuid: str, now: datetime, *, session_id: int, page_path: str,
                  event_name: str | None = None) -> bool:
    if db.query(AnalyticsPageView.id).filter(AnalyticsPageView.event_uuid == event_uuid).first():
        return True
    if db.query(AnalyticsEvent.id).filter(AnalyticsEvent.event_uuid == event_uuid).first():
        return True
    cutoff = now - timedelta(seconds=PAGE_VIEW_DEDUPE_SECONDS)
    if event_name is None:
        return db.query(AnalyticsPageView.id).filter(
            AnalyticsPageView.session_id == session_id,
            AnalyticsPageView.page_path == page_path,
            AnalyticsPageView.created_at >= cutoff,
        ).first() is not None
    return db.query(AnalyticsEvent.id).filter(
        AnalyticsEvent.session_id == session_id,
        AnalyticsEvent.event_name == event_name,
        AnalyticsEvent.created_at >= cutoff,
    ).first() is not None


def _prepare(request: Request, db: Session, user: User | None, cfg: AnalyticsConfig, payload: dict,
             page_path: str) -> tuple[TrackOutcome | None, AnalyticsVisitor, AnalyticsSession]:
    """Trả (outcome dừng nếu bị loại, visitor, session)."""
    # Luôn dùng giờ SERVER (UTC) — không tin timestamp do client gửi lên.
    now = datetime.utcnow()
    excluded, reason = _should_exclude(request, user, cfg)
    if excluded:
        return TrackOutcome(recorded=False, reason=reason), None, None  # type: ignore[return-value]

    consent = (request.cookies.get(COOKIE_CONSENT) or "unknown").strip().lower()
    visitor = _get_visitor(db, request, user, now, consent)
    ua = request.headers.get("user-agent", "")
    device, browser, operating_system = parse_user_agent(ua)
    referrer = sanitize_referrer(payload.get("referrer") or request.headers.get("referer") or "")
    own_hosts = (request.url.hostname or "",)
    utm_source = str(payload.get("utm_source") or "")[:120]
    utm_medium = str(payload.get("utm_medium") or "")[:120]
    source = classify_source(referrer, utm_source, utm_medium, own_hosts)
    session = _get_session(
        db, request, visitor, user, now, cfg,
        page_path=page_path, referrer=referrer, source=source,
        device=device, browser=browser, operating_system=operating_system,
    )
    return None, visitor, session


def _outcome(recorded: bool, reason: str, visitor: AnalyticsVisitor, session: AnalyticsSession,
             timeout_minutes: int, secure: bool) -> TrackOutcome:
    return TrackOutcome(
        recorded=recorded,
        reason=reason,
        visitor_uuid=visitor.visitor_uuid,
        session_uuid=session.session_uuid,
        session_timeout_minutes=timeout_minutes,
        cookies=_cookies(visitor.visitor_uuid, session.session_uuid, timeout_minutes, secure),
    )


def _secure(request: Request) -> bool:
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "").split(",")[0].strip()
    return proto == "https"


# ============================================================
# Public API của service
# ============================================================
def record_page_view(db: Session, request: Request, user: User | None, payload: dict,
                     cfg: AnalyticsConfig) -> TrackOutcome:
    if not cfg.enabled:
        return TrackOutcome(recorded=False, reason="disabled")
    if not _consent_allows(request, cfg):
        return TrackOutcome(recorded=False, reason="consent")

    page_path = sanitize_page_path(payload.get("page_path") or request.url.path)
    stopping, visitor, session = _prepare(request, db, user, cfg, payload, page_path)
    if stopping is not None:
        return stopping

    now = datetime.utcnow()
    timeout = cfg.session_timeout_minutes
    secure = _secure(request)

    if payload.get("heartbeat"):
        delta = int(payload.get("engagement_seconds") or 0)
        delta = max(0, min(delta, MAX_ENGAGEMENT_STEP_SECONDS))
        session.last_activity_at = now
        session.duration_seconds = max(0, int((now - session.started_at).total_seconds()))
        session.engagement_duration_seconds = int(session.engagement_duration_seconds or 0) + delta
        if delta:
            last_pv = (
                db.query(AnalyticsPageView)
                .filter(AnalyticsPageView.session_id == session.id)
                .order_by(AnalyticsPageView.created_at.desc(), AnalyticsPageView.id.desc())
                .first()
            )
            if last_pv is not None:
                last_pv.engagement_seconds = int(last_pv.engagement_seconds or 0) + delta
        db.commit()
        return _outcome(True, "heartbeat", visitor, session, timeout, secure)

    event_uuid = _valid_event_uuid(payload.get("event_uuid"))
    if _is_duplicate(db, event_uuid, now, session_id=session.id, page_path=page_path):
        db.commit()
        return _outcome(False, "duplicate", visitor, session, timeout, secure)

    page_view = AnalyticsPageView(
        event_uuid=event_uuid,
        visitor_id=visitor.id,
        session_id=session.id,
        user_id=visitor.user_id,
        page_path=page_path,
        page_title=str(payload.get("page_title") or "")[:300],
        referrer_domain=referrer_domain(sanitize_referrer(str(payload.get("referrer") or request.headers.get("referer") or ""))),
        traffic_source=session.traffic_source,
        device_type=session.device_type,
        browser=session.browser,
        utm_source=str(payload.get("utm_source") or "")[:120],
        utm_medium=str(payload.get("utm_medium") or "")[:120],
        utm_campaign=str(payload.get("utm_campaign") or "")[:120],
        engagement_seconds=0,
    )
    db.add(page_view)
    session.page_view_count = int(session.page_view_count or 0) + 1
    session.exit_page = page_path
    session.last_activity_at = now
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return _outcome(False, "duplicate", visitor, session, timeout, secure)
    return _outcome(True, "page_view", visitor, session, timeout, secure)


def record_event(db: Session, request: Request, user: User | None, payload: dict,
                 cfg: AnalyticsConfig) -> TrackOutcome:
    if not cfg.enabled:
        return TrackOutcome(recorded=False, reason="disabled")
    if not cfg.event_tracking_enabled:
        return TrackOutcome(recorded=False, reason="event_tracking_disabled")
    if not _consent_allows(request, cfg):
        return TrackOutcome(recorded=False, reason="consent")

    event_name = str(payload.get("event_name") or "")
    event_name, category = resolve_event(db, event_name, payload.get("event_category"))
    page_path = sanitize_page_path(payload.get("page_path") or request.url.path)
    stopping, visitor, session = _prepare(request, db, user, cfg, payload, page_path)
    if stopping is not None:
        return stopping

    now = datetime.utcnow()
    event_uuid = _valid_event_uuid(payload.get("event_uuid"))
    if _is_duplicate(db, event_uuid, now, session_id=session.id, page_path=page_path, event_name=event_name):
        db.commit()
        return _outcome(False, "duplicate", visitor, session, cfg.session_timeout_minutes, _secure(request))

    db.add(
        AnalyticsEvent(
            event_uuid=event_uuid,
            visitor_id=visitor.id,
            session_id=session.id,
            user_id=visitor.user_id,
            event_name=event_name,
            event_category=category,
            page_path=page_path,
            properties=_clean_properties(payload.get("properties")),
        )
    )
    session.event_count = int(session.event_count or 0) + 1
    session.last_activity_at = now
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        return _outcome(False, "duplicate", visitor, session, cfg.session_timeout_minutes, _secure(request))
    return _outcome(True, "event", visitor, session, cfg.session_timeout_minutes, _secure(request))


def set_consent(db: Session, request: Request, status: str) -> str:
    """Lưu consent vào visitor hiện có (nếu đã có cookie) — cookie do router set."""
    visitor_uuid = (request.cookies.get(COOKIE_VISITOR) or "").strip()
    if visitor_uuid:
        visitor = db.query(AnalyticsVisitor).filter(AnalyticsVisitor.visitor_uuid == visitor_uuid).first()
        if visitor is not None:
            visitor.consent_status = status
            db.commit()
    return status


def config_snapshot(db: Session, cfg: AnalyticsConfig) -> dict:
    return {
        "enabled": cfg.enabled,
        "consent_required": cfg.consent_required,
        "session_timeout_minutes": cfg.session_timeout_minutes,
        "event_tracking_enabled": cfg.event_tracking_enabled,
        "batch_interval_ms": 5000,
        "max_batch_size": 20,
        "status": analytics_settings.get_status(db),
    }
