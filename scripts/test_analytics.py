"""Test module VinaFintech Analytics — chạy: python scripts/test_analytics.py

Dùng DB SQLite tạm (không chạm dữ liệu thật) + TestClient, kiểm tra các kịch bản
trong yêu cầu: visitor ẩn danh/đăng nhập, session 30 phút, chống trùng, consent,
bot, phân quyền admin, DAU/WAU/MAU, adoption rate và aggregation idempotent.
"""
import os
import sys
from datetime import datetime, timedelta
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
try:
    sys.stdout.reconfigure(encoding="utf-8")
except Exception:  # noqa: BLE001 — Python < 3.7 hoặc stdout bị redirect
    pass

DB_PATH = ROOT / ".cache" / "test_analytics.db"
DB_PATH.parent.mkdir(parents=True, exist_ok=True)
if DB_PATH.exists():
    DB_PATH.unlink()
os.environ["DATABASE_URL"] = f"sqlite:///{DB_PATH.as_posix()}"

from fastapi.testclient import TestClient  # noqa: E402

from app.core.security import create_access_token, get_password_hash  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.db_schema import ensure_schema  # noqa: E402
from app.main import app  # noqa: E402
from app.models import RoleEnum, User  # noqa: E402
from app.models_analytics import (  # noqa: E402
    AnalyticsDailyStat,
    AnalyticsEvent,
    AnalyticsEventRegistry,
    AnalyticsPageView,
    AnalyticsSession,
    AnalyticsVisitor,
)
from app.services.analytics import aggregation  # noqa: E402
from app.services.analytics import settings as analytics_settings  # noqa: E402
from app.services.analytics import tracking  # noqa: E402

PASS = 0
FAIL = 0


def check(name, condition, detail=""):
    global PASS, FAIL
    if condition:
        PASS += 1
        print(f"  PASS  {name}")
    else:
        FAIL += 1
        print(f"  FAIL  {name}  {detail}")


def make_user(email, role):
    db = SessionLocal()
    try:
        user = User(
            email=email,
            full_name=email,
            hashed_password=get_password_hash("secret123"),
            role=role,
            is_active=True,
        )
        db.add(user)
        db.commit()
        db.refresh(user)
        return user.id
    finally:
        db.close()


def token_for(user_id):
    return create_access_token(str(user_id))


def auth(user_id):
    return {"Authorization": f"Bearer {token_for(user_id)}"}


def counts():
    db = SessionLocal()
    try:
        return {
            "visitors": db.query(AnalyticsVisitor).count(),
            "sessions": db.query(AnalyticsSession).count(),
            "page_views": db.query(AnalyticsPageView).count(),
            "events": db.query(AnalyticsEvent).count(),
        }
    finally:
        db.close()


def test_anonymous_and_session():
    print("anonymous visitor + session")
    ensure_schema()
    admin_id = make_user("admin@test.local", RoleEnum.admin)
    member_id = make_user("member@test.local", RoleEnum.member)

    db = SessionLocal()
    try:
        tracking.ensure_registry(db)
    finally:
        db.close()

    client = TestClient(app)
    resp = client.post("/api/analytics/track/pageview", json={"page_path": "/", "page_title": "Trang chủ"})
    check("page view ghi nhận", resp.status_code == 202 and resp.json()["recorded"] is True, resp.text)
    check("cookie visitor được set", tracking.COOKIE_VISITOR in client.cookies, dict(client.cookies))

    same_uuid = "6f1c1f9e-0a3e-4d4e-9a67-8f3f8f3c1a11"
    first = client.post("/api/analytics/track/pageview", json={"page_path": "/tin-tuc", "event_uuid": same_uuid})
    second = client.post("/api/analytics/track/pageview", json={"page_path": "/tin-tuc", "event_uuid": same_uuid})
    check("page view mới ghi nhận", first.json()["recorded"] is True, first.text)
    check("event_uuid trùng bị bỏ qua", second.json()["recorded"] is False and second.json()["reason"] == "duplicate", second.text)

    # Cùng 1 visitor xem nhiều trang → cùng session
    db = SessionLocal()
    try:
        session = db.query(AnalyticsSession).order_by(AnalyticsSession.id.desc()).first()
        check("một session chứa nhiều page view", session.page_view_count == 2, session.page_view_count)
        check("landing page đúng", session.landing_page == "/", session.landing_page)
        check("exit page cập nhật", session.exit_page == "/tin-tuc", session.exit_page)
    finally:
        db.close()

    # Hết hạn session sau 30 phút
    db = SessionLocal()
    try:
        session = db.query(AnalyticsSession).order_by(AnalyticsSession.id.desc()).first()
        old_id = session.id
        session.last_activity_at = datetime.utcnow() - timedelta(minutes=31)
        db.commit()
    finally:
        db.close()
    client.post("/api/analytics/track/pageview", json={"page_path": "/co-phieu"})
    db = SessionLocal()
    try:
        sessions = db.query(AnalyticsSession).order_by(AnalyticsSession.id.desc()).all()
        check("session hết hạn → tạo session mới", sessions[0].id != old_id, [s.id for s in sessions])
        check("session cũ được đóng", sessions[1].ended_at is not None, sessions[1].ended_at)
        check("visitor không đổi", sessions[0].visitor_id == sessions[1].visitor_id)
    finally:
        db.close()

    # Bot
    bot = TestClient(app)
    bot_resp = bot.post(
        "/api/analytics/track/pageview",
        json={"page_path": "/"},
        headers={"User-Agent": "Googlebot/2.1 (+http://www.google.com/bot.html)"},
    )
    check("bot bị loại trừ", bot_resp.json()["recorded"] is False and bot_resp.json()["reason"] == "bot", bot_resp.text)

    # Consent denied
    denied = TestClient(app)
    denied.cookies.set(tracking.COOKIE_CONSENT, "denied")
    denied_resp = denied.post("/api/analytics/track/pageview", json={"page_path": "/"})
    check("consent denied → không ghi", denied_resp.json()["recorded"] is False and denied_resp.json()["reason"] == "consent", denied_resp.text)

    # Admin traffic
    admin_client = TestClient(app)
    admin_resp = admin_client.post("/api/analytics/track/pageview", json={"page_path": "/QuanTri"}, headers=auth(admin_id))
    check("admin traffic bị loại trừ", admin_resp.json()["recorded"] is False and admin_resp.json()["reason"] == "admin", admin_resp.text)

    return client, admin_id, member_id


def test_events_and_auth_link(client, member_id):
    print("event tracking + liên kết user")
    bad = client.post("/api/analytics/track/event", json={"event_name": "Bad Name!"})
    check("event không hợp lệ bị từ chối", bad.status_code == 400, bad.text)

    ok = client.post(
        "/api/analytics/track/event",
        json={
            "event_name": "news_read",
            "page_path": "/tin-tuc/bai-viet-1",
            "properties": {"article_id": 12, "reading_duration_seconds": 42, "email": "a@b.c", "token": "x"},
        },
    )
    check("event hợp lệ được ghi", ok.status_code == 202 and ok.json()["recorded"] is True, ok.text)

    db = SessionLocal()
    try:
        event = db.query(AnalyticsEvent).filter(AnalyticsEvent.event_name == "news_read").first()
        check("properties giữ allowlist", '"article_id"' in event.properties and "email" not in event.properties, event.properties)
    finally:
        db.close()

    # Member đăng nhập sau khi đã có visitor cookie → cùng visitor, gắn user_id
    db = SessionLocal()
    try:
        visitors_before = db.query(AnalyticsVisitor).count()
    finally:
        db.close()
    resp = client.post("/api/analytics/track/pageview", json={"page_path": "/taikhoan"}, headers=auth(member_id))
    check("pageview user đăng nhập ghi nhận", resp.json()["recorded"] is True, resp.text)
    db = SessionLocal()
    try:
        visitors_after = db.query(AnalyticsVisitor).count()
        registered = db.query(AnalyticsVisitor).filter(AnalyticsVisitor.user_id == member_id).first()
        check("không tạo visitor mới khi đăng nhập", visitors_after == visitors_before, (visitors_before, visitors_after))
        check("visitor được gắn user_id", registered is not None and registered.visitor_type == "registered")
    finally:
        db.close()

    # Dynamic registry + tắt event
    dyn = client.post("/api/analytics/track/event", json={"event_name": "new_feature_click", "event_category": "stock"})
    check("event mới tự đăng ký", dyn.status_code == 202 and dyn.json()["recorded"] is True, dyn.text)
    db = SessionLocal()
    try:
        row = db.query(AnalyticsEventRegistry).filter(AnalyticsEventRegistry.event_name == "new_feature_click").first()
        row.is_enabled = False
        db.commit()
    finally:
        db.close()
    disabled = client.post("/api/analytics/track/event", json={"event_name": "new_feature_click"})
    check("event bị tắt không ghi", disabled.status_code == 400, disabled.text)


def test_admin_permissions_and_settings(client, admin_id, member_id):
    print("phân quyền + cấu hình")
    anon = TestClient(app).get("/api/admin/analytics/overview")
    member = TestClient(app).get("/api/admin/analytics/overview", headers=auth(member_id))
    admin_client = TestClient(app)
    admin_ok = admin_client.get("/api/admin/analytics/overview", headers=auth(admin_id))
    check("khách không vào được dashboard (401)", anon.status_code == 401, anon.status_code)
    check("member không vào được dashboard (403)", member.status_code == 403, member.status_code)
    check("admin vào được dashboard", admin_ok.status_code == 200, admin_ok.text[:200])

    overview = admin_ok.json()
    check("overview có KPI", overview["kpis"]["page_views"] >= 1, overview["kpis"])
    check("DAU >= 1", overview["kpis"]["dau"] >= 1, overview["kpis"])

    put = admin_client.put(
        "/api/admin/analytics/settings",
        headers=auth(admin_id),
        json={"session_timeout_minutes": 45, "engaged_min_pageviews": 3},
    )
    check("lưu cấu hình", put.status_code == 200 and put.json()["settings"]["session_timeout_minutes"] == 45, put.text)

    # Tắt tracking
    admin_client.put("/api/admin/analytics/settings", headers=auth(admin_id), json={"enabled": False})
    off = client.post("/api/analytics/track/pageview", json={"page_path": "/tracking-off"})
    check("tracking tắt → không ghi", off.json()["recorded"] is False and off.json()["reason"] == "disabled", off.text)
    admin_client.put("/api/admin/analytics/settings", headers=auth(admin_id), json={"enabled": True})

    # Export CSV
    export = admin_client.get("/api/admin/analytics/export?kind=pages&preset=last_7_days", headers=auth(admin_id))
    check("xuất CSV", export.status_code == 200 and "page_path" in export.text, export.status_code)


def test_dau_wau_mau_and_adoption():
    print("DAU/WAU/MAU + adoption + aggregation")
    from app.services.analytics import insights

    db = SessionLocal()
    try:
        now = datetime.utcnow()
        # 3 visitor: hôm nay, 3 ngày trước, 40 ngày trước
        for idx, delta_days in enumerate((0, 3, 40), start=1):
            visitor = AnalyticsVisitor(
                visitor_uuid=f"00000000-0000-4000-8000-00000000000{idx}",
                user_id=None,
                visitor_type="anonymous",
                first_seen_at=now - timedelta(days=delta_days),
                last_seen_at=now,
            )
            db.add(visitor)
            db.flush()
            session = AnalyticsSession(
                session_uuid=f"10000000-0000-4000-8000-00000000000{idx}",
                visitor_id=visitor.id,
                started_at=now - timedelta(days=delta_days),
                last_activity_at=now - timedelta(days=delta_days),
                landing_page="/",
                exit_page="/",
                page_view_count=2,
            )
            db.add(session)
            db.flush()
            db.add(
                AnalyticsPageView(
                    event_uuid=f"20000000-0000-4000-8000-00000000000{idx}",
                    visitor_id=visitor.id,
                    session_id=session.id,
                    page_path="/",
                    created_at=now - timedelta(days=delta_days),
                )
            )
        db.commit()

        today = insights.resolve_range("today", None, None)
        kpis = insights.overview(db, today)["kpis"]
        check("DAU đếm đúng", kpis["dau"] == 2, kpis["dau"])  # visitor test trước + visitor hôm nay
        check("WAU >= DAU", kpis["wau"] >= kpis["dau"], (kpis["wau"], kpis["dau"]))
        check("MAU >= WAU", kpis["mau"] >= kpis["wau"], (kpis["mau"], kpis["wau"]))

        # Feature adoption: event của 1/2 visitor hôm nay
        db.add(
            AnalyticsEvent(
                event_uuid="30000000-0000-4000-8000-000000000001",
                visitor_id=db.query(AnalyticsVisitor).filter(AnalyticsVisitor.visitor_uuid.endswith("1")).first().id,
                session_id=db.query(AnalyticsSession).order_by(AnalyticsSession.id.desc()).first().id,
                event_name="news_read",
                event_category="news",
                page_path="/tin-tuc",
                properties="{}",
                created_at=datetime.utcnow(),
            )
        )
        db.commit()
        features = insights.features_analytics(db, today)
        news = next((x for x in features["items"] if x["feature_name"] == "news"), None)
        check("feature adoption tính theo visitor", news is not None and 0 < news["adoption_rate"] <= 100, features)
    finally:
        db.close()


def test_aggregation_idempotent():
    print("aggregation idempotent")
    db = SessionLocal()
    try:
        cfg = analytics_settings.load(db)
        today = __import__("app.services.analytics.timeutil", fromlist=["local_today"]).local_today()
        first = aggregation.aggregate_day(db, today, cfg)
        db.commit()
        snapshot = (first.page_views, first.total_sessions, first.total_events, first.new_visitors)
        second = aggregation.aggregate_day(db, today, cfg)
        db.commit()
        after = (second.page_views, second.total_sessions, second.total_events, second.new_visitors)
        check("chạy lại không cộng trùng", snapshot == after, (snapshot, after))
        rows = db.query(AnalyticsDailyStat).filter(AnalyticsDailyStat.stat_date == today).count()
        check("daily stat duy nhất theo ngày", rows == 1, rows)
    finally:
        db.close()


def test_bounce_and_engaged():
    print("bounce / engaged session")
    db = SessionLocal()
    try:
        analytics_settings.update(db, {"engaged_min_pageviews": 2, "engaged_min_seconds": 10})
        # Tạo 1 phiên chỉ xem 1 trang (bounce) đã quá timeout.
        old = datetime.utcnow() - timedelta(hours=2)
        visitor = AnalyticsVisitor(
            visitor_uuid="40000000-0000-4000-8000-000000000001",
            visitor_type="anonymous",
            first_seen_at=old,
            last_seen_at=old,
        )
        db.add(visitor)
        db.flush()
        db.add(
            AnalyticsSession(
                session_uuid="50000000-0000-4000-8000-000000000001",
                visitor_id=visitor.id,
                started_at=old,
                last_activity_at=old,
                landing_page="/",
                exit_page="/",
                page_view_count=1,
            )
        )
        db.commit()
        # Giả lập mọi phiên đã kết thúc (quá timeout) để close_stale_sessions xử lý.
        db.query(AnalyticsSession).update(
            {AnalyticsSession.last_activity_at: old},
            synchronize_session=False,
        )
        db.commit()
        cfg = analytics_settings.load(db)
        aggregation.close_stale_sessions(db, cfg)
        db.commit()
        sessions = db.query(AnalyticsSession).all()
        check("session 2 page view không phải bounce", any(s.is_bounce is False for s in sessions), [s.is_bounce for s in sessions])
        check("có session bounce (1 page view)", any(s.is_bounce is True for s in sessions), [s.is_bounce for s in sessions])
    finally:
        db.close()


def main():
    client, admin_id, member_id = test_anonymous_and_session()
    test_events_and_auth_link(client, member_id)
    test_admin_permissions_and_settings(client, admin_id, member_id)
    test_dau_wau_mau_and_adoption()
    test_aggregation_idempotent()
    test_bounce_and_engaged()
    print(f"\n{PASS} passed, {FAIL} failed")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
