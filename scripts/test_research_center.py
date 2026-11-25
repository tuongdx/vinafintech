"""Kiểm thử tích hợp Research Center (không cần Internet).

Chạy: ``python scripts/test_research_center.py``

- Dùng DB tạm ``test_research_center.db`` (không đụng ``vinafintech.db``).
- Dựng HTTP server nội bộ giả lập website công ty chứng khoán (danh sách → chi tiết → PDF).
- Chạy toàn bộ pipeline thật: crawl → tải PDF → trích xuất → metadata → duyệt → API public.
"""
from __future__ import annotations

import os
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
try:  # console Windows mặc định cp1252 → ép UTF-8 để in tiếng Việt/emoji
    sys.stdout.reconfigure(encoding="utf-8")
    sys.stderr.reconfigure(encoding="utf-8")
except Exception:  # noqa: BLE001
    pass
TEST_DB = ROOT / "test_research_center.db"
os.environ["DATABASE_URL"] = f"sqlite:///{TEST_DB.as_posix()}"
# Test không gọi AI thật (tránh phụ thuộc mạng/chi phí): ép key rỗng.
os.environ["DEEPSEEK_API_KEY"] = ""

for suffix in ("", "-wal", "-shm"):
    candidate = Path(str(TEST_DB) + suffix)
    if candidate.exists():
        candidate.unlink()


def build_pdf(text: str) -> bytes:
    """PDF 1 trang tối giản (Helvetica) — đủ để pypdf trích xuất text."""
    stream = f"BT /F1 12 Tf 72 720 Td ({text}) Tj ET".encode("latin-1", "replace")
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 5 0 R >> >> >>",
        b"<< /Length " + str(len(stream)).encode() + b" >>\nstream\n" + stream + b"\nendstream",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for index, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{index} 0 obj\n".encode() + body + b"\nendobj\n"
    xref_at = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets[1:]:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_at}\n%%EOF\n"
    ).encode()
    return bytes(out)


PDF_BYTES = build_pdf(
    "Bao cao phan tich FPT - Khuyen nghi MUA. Gia muc tieu 45.000 dong. "
    "Doanh thu du kien tang 18 phan tram, loi nhuan sau thue tang 22 phan tram."
)

LIST_HTML = b"""<!DOCTYPE html><html><body>
<nav><a href="/gioi-thieu">Gioi thieu</a></nav>
<div class="reports">
  <a href="/detail.html">Bao cao phan tich FPT - MUA - 20/11/2026</a>
  <a href="/report.pdf">Bao cao nganh ngan hang 19/11/2026</a>
</div>
</body></html>"""

DETAIL_HTML = b"""<!DOCTYPE html><html><body>
<h1>Bao cao phan tich FPT - MUA</h1>
<p>Ngay phat hanh 20/11/2026</p>
<a href="/report.pdf">Tai bao cao PDF</a>
</body></html>"""

# Danh sách nhiều trang: trang 1 → <link rel="next"> → trang 2 → a[rel=next] → trang 3.
PAGED_1 = b"""<!DOCTYPE html><html><head>
<link rel="next" href="/paged-2.html" />
</head><body>
<div class="reports">
  <a href="/paged-a.html">Bao cao phan tich FPT - MUA - 20/11/2026</a>
  <a href="/paged-b.pdf">Bao cao nganh ngan hang 19/11/2026</a>
</div>
</body></html>"""

PAGED_2 = b"""<!DOCTYPE html><html><body>
<div class="reports">
  <a href="/paged-b.pdf">Bao cao nganh ngan hang 19/11/2026</a>
  <a href="/paged-c.html">Bao cao cap nhat HPG - MUA 18/11/2026</a>
  <a rel="next" href="/paged-3.html">Sau</a>
</div>
</body></html>"""

PAGED_3 = b"""<!DOCTYPE html><html><body>
<div class="reports">
  <a href="/paged-d.html">Bao cao chien luoc thi truong 17/11/2026</a>
</div>
</body></html>"""

# Phân trang render bằng JS (không href) — crawler phải tự dò tham số ?page=N.
PROBE_HTML = """<!DOCTYPE html><html><body>
<div class="reports">{items}</div>
<div class="styles_pagination__K8lbt"><ul class="styles_mainPaging__VB0Gd">
  <li><i class="bi bi-arrow-left"></i></li>
  <li class="styles_activePage__i9__V"><p class="body1-global">01</p></li>
  <li><p class="body1-global">02</p></li>
  <li><i class="bi bi-arrow-right"></i></li>
</ul></div>
</body></html>"""

PROBE_1 = PROBE_HTML.format(items=(
    '<a href="/probe-a.html">Bao cao phan tich AAA - MUA 20/11/2026</a>'
    '<a href="/probe-b.pdf">Bao cao nganh thep 19/11/2026</a>'
)).encode("utf-8")

PROBE_2 = PROBE_HTML.format(items=(
    '<a href="/probe-c.html">Bao cao cap nhat CCC - MUA 18/11/2026</a>'
    '<a href="/probe-d.html">Bao cao chien luoc thi truong 17/11/2026</a>'
)).encode("utf-8")


REQUESTS: dict[str, int] = {}


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802
        path, _, query = self.path.partition("?")
        REQUESTS[self.path] = REQUESTS.get(self.path, 0) + 1
        if path in ("/list.html", "/"):
            body, ctype = LIST_HTML, "text/html; charset=utf-8"
        elif path == "/probe.html":
            body = PROBE_2 if "page=2" in query else PROBE_1
            ctype = "text/html; charset=utf-8"
        elif path == "/paged-1.html":
            body, ctype = PAGED_1, "text/html; charset=utf-8"
        elif self.path == "/paged-2.html":
            body, ctype = PAGED_2, "text/html; charset=utf-8"
        elif self.path == "/paged-3.html":
            body, ctype = PAGED_3, "text/html; charset=utf-8"
        elif self.path == "/detail.html":
            body, ctype = DETAIL_HTML, "text/html; charset=utf-8"
        elif self.path == "/report.pdf":
            body, ctype = PDF_BYTES, "application/pdf"
        else:
            body, ctype = b"not found", "text/plain"
        self.send_response(200 if ctype != "text/plain" else 404)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):  # tắt log server test
        return


def main() -> int:
    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{port}"

    from fastapi.testclient import TestClient

    from app.core.security import get_password_hash
    from app.db import SessionLocal
    from app.db_schema import ensure_schema
    from app.main import app
    from app.models import ResearchReport, RoleEnum, User
    from app.services import research_service

    ensure_schema()
    with SessionLocal() as db:
        research_service.ensure_seed_sources(db)
        if not db.query(User).filter(User.email == "research-admin@example.com").first():
            db.add(User(
                email="research-admin@example.com",
                full_name="Research Admin",
                hashed_password=get_password_hash("Secret123!"),
                role=RoleEnum.super_admin,
                is_active=True,
                email_verified=True,
            ))
            db.commit()

    checks: list[tuple[str, bool, str]] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append((name, bool(ok), detail))
        print(("✅" if ok else "❌"), name, ("— " + detail) if detail else "")

    # Crawler duyệt phân trang: trang 1 → rel=next → trang 2 → a[rel=next] → trang 3.
    from app.models import ResearchSource
    from app.services import research_crawler

    paged_source = ResearchSource(
        code="paged-test", name="Paged Test", website=base,
        listing_url=f"{base}/paged-1.html", crawler_type="html", link_selector=".reports",
    )
    paged = research_crawler.parse_listing(paged_source)
    check("Phân trang HTML: gom báo cáo từ nhiều trang danh sách", len(paged) == 4, f"{len(paged)} ứng viên")
    check("Phân trang HTML: bỏ link trùng giữa các trang",
          len({item['url'] for item in paged}) == len(paged) == 4, f"{len(paged)} link")

    first_page = research_crawler.parse_listing(paged_source, max_pages=1)
    check("Phân trang HTML: tôn trọng max_pages", len(first_page) == 2, f"{len(first_page)} ứng viên")

    # Đã có toàn bộ URL trong DB → dừng sau nhiều trang liên tiếp không có báo cáo mới.
    incremental = research_crawler.parse_listing(
        paged_source, known_urls={item["url"] for item in paged}
    )
    check("Phân trang HTML: dừng sớm khi các trang đã thu thập hết",
          bool(incremental) and REQUESTS.get("/paged-3.html", 0) == 1,
          f"{len(incremental)} ứng viên, paged-3 tải {REQUESTS.get('/paged-3.html', 0)} lần")

    # Phân trang JS không có href → tự dò ?page=N và kiểm chứng bằng nội dung.
    probe_source = ResearchSource(
        code="probe-test", name="Probe Test", website=base,
        listing_url=f"{base}/probe.html", crawler_type="html", link_selector=".reports",
    )
    probed = research_crawler.parse_listing(probe_source)
    check("Phân trang JS: tự dò tham số ?page=N",
          len(probed) == 4 and REQUESTS.get("/probe.html?page=2", 0) >= 1,
          f"{len(probed)} ứng viên, page=2 tải {REQUESTS.get('/probe.html?page=2', 0)} lần")

    with TestClient(app) as client:
        login = client.post("/api/auth/login", json={"email": "research-admin@example.com", "password": "Secret123!"})
        check("Đăng nhập admin", login.status_code == 200, str(login.status_code))
        token = (login.json() or {}).get("access_token", "")
        headers = {"Authorization": f"Bearer {token}"}

        stats = client.get("/api/research/stats")
        check("Public stats (chưa có báo cáo)", stats.status_code == 200 and stats.json()["total_reports"] == 0,
              stats.text[:120])

        sources = client.get("/api/admin/research/sources", headers=headers)
        check("Admin: danh sách nguồn seed", sources.status_code == 200 and len(sources.json()) >= 17,
              f"{len(sources.json()) if sources.status_code == 200 else sources.status_code} nguồn")

        create = client.post("/api/admin/research/sources", headers=headers, json={
            "code": "test-broker",
            "name": "Test Broker",
            "short_name": "TEST",
            "website": base,
            "listing_url": f"{base}/list.html",
            "crawler_type": "html",
            "link_selector": ".reports",
            "enabled": True,
            "sync_interval_minutes": 120,
        })
        check("Admin: thêm nguồn mới", create.status_code == 200, create.text[:200])
        source_id = (create.json() or {}).get("id")

        job = client.post(f"/api/admin/research/sources/{source_id}/crawl", headers=headers)
        check("Admin: chạy crawler thủ công (trả job ngay)", job.status_code == 200 and job.json()["status"] in ("queued", "running"),
              job.text[:160])
        job_id = (job.json() or {}).get("id")

        final = None
        for _ in range(120):
            time.sleep(0.5)
            rows = client.get("/api/admin/research/jobs", headers=headers).json()
            rows = rows if isinstance(rows, list) else []
            final = next((row for row in rows if row.get("id") == job_id), None)
            if final and final["status"] in ("success", "error"):
                break
        check("Crawler chạy xong", bool(final) and final["status"] == "success", str(final))

        listing = client.get("/api/admin/research/reports", headers=headers)
        items = listing.json().get("items", []) if listing.status_code == 200 else []
        check("Thu thập báo cáo + gộp bản trùng nội dung", len(items) == 1, f"{len(items)} báo cáo")

        with SessionLocal() as db:
            reports = db.query(ResearchReport).order_by(ResearchReport.id).all()
            fpt = next((r for r in reports if "FPT" in (r.title or "")), None)
            check("Trích xuất nội dung PDF", bool(fpt and fpt.download_status == "done" and fpt.content_chars > 80),
                  f"{getattr(fpt, 'download_status', '')} / {getattr(fpt, 'content_chars', 0)} ký tự")
            check("Suy ra khuyến nghị + giá mục tiêu",
                  bool(fpt and fpt.recommendation == "MUA" and fpt.target_price == 45000),
                  f"{getattr(fpt, 'recommendation', '')} / {getattr(fpt, 'target_price', '')}")
            symbol_map = research_service.get_report_symbols(db, fpt.id) if fpt else []
            check("Nhận diện mã cổ phiếu", "FPT" in symbol_map, str(symbol_map))
            report_id = fpt.id if fpt else 0

        visible = client.patch(f"/api/admin/research/reports/{report_id}", headers=headers,
                               json={"is_visible": True, "pdf_allowed": True})
        check("Admin: sửa metadata + quyền PDF", visible.status_code == 200 and visible.json()["pdf_allowed"] is True,
              visible.text[:160])

        public_list = client.get("/api/research/reports?q=FPT")
        check("Public: ẩn báo cáo chưa duyệt nội dung AI",
              public_list.status_code == 200 and public_list.json()["total"] == 0,
              public_list.text[:160])

        detail = client.get(f"/api/research/reports/{report_id}")
        check("Public: chi tiết báo cáo chưa duyệt trả 404", detail.status_code == 404, str(detail.status_code))

        with SessionLocal() as db:
            fpt = db.query(ResearchReport).filter(ResearchReport.id == report_id).first()
            fpt.ai_status = "done"
            fpt.ai_summary = "Tóm tắt AI kiểm thử: FPT duy trì đà tăng trưởng."
            fpt.ai_thesis = "Luận điểm kiểm thử"
            db.commit()
        approve = client.post(f"/api/admin/research/reports/{report_id}/approve?approved=true", headers=headers)
        check("Admin: duyệt kết quả AI", approve.status_code == 200 and approve.json()["ai_approved"] is True,
              approve.text[:160])
        detail_approved = client.get(f"/api/research/reports/{report_id}")
        check("Public: chỉ hiện nội dung AI sau khi duyệt",
              detail_approved.json().get("ai_summary", "").startswith("Tóm tắt AI kiểm thử"),
              detail_approved.text[:160])
        check("Public: PDF chỉ trả khi được cấp quyền", detail_approved.json().get("pdf_url", "").endswith(".pdf"),
              str(detail_approved.json().get("pdf_url")))

        approved_list = client.get("/api/research/reports?q=FPT")
        check("Public: hiện báo cáo sau khi duyệt AI",
              approved_list.status_code == 200 and approved_list.json()["total"] >= 1,
              approved_list.text[:160])

        filtered = client.get("/api/research/reports?symbol=FPT&sort=oldest&page_size=5")
        check("Public: lọc theo mã + sắp xếp", filtered.status_code == 200, filtered.text[:120])

        try:
            filtered.json()["items"][0]["symbols"].index("FPT")
            ok_symbols = True
        except Exception:
            ok_symbols = False
        check("Public: trả danh sách mã", ok_symbols)

        check_resp = client.post(f"/api/admin/research/sources/{source_id}/test", headers=headers)
        check("Admin: kiểm tra trạng thái nguồn (job nền)", check_resp.status_code == 200, check_resp.text[:120])

        settings_resp = client.put("/api/admin/research/settings", headers=headers,
                                   json={"auto_sync_enabled": False, "max_reports_per_run": 10})
        check("Admin: cập nhật lịch đồng bộ", settings_resp.status_code == 200 and settings_resp.json()["max_reports_per_run"] == 10,
              settings_resp.text[:160])

        sync_resp = client.post("/api/admin/research/sync", headers=headers)
        check("Admin: đồng bộ tất cả nguồn tạo tác vụ nền", sync_resp.status_code == 200 and sync_resp.json()["job_type"] == "sync_all",
              sync_resp.text[:160])

        # Ẩn báo cáo → người dùng không thấy (404), hiện lại → thấy.
        client.patch(f"/api/admin/research/reports/{report_id}", headers=headers, json={"is_visible": False})
        hidden = client.get(f"/api/research/reports/{report_id}")
        client.patch(f"/api/admin/research/reports/{report_id}", headers=headers, json={"is_visible": True})
        check("Phân quyền hiển thị: báo cáo ẩn trả 404", hidden.status_code == 404, str(hidden.status_code))

        logs = client.get("/api/admin/research/logs?limit=50", headers=headers)
        check("Admin: nhật ký hệ thống", logs.status_code == 200 and len(logs.json()) > 0, f"{len(logs.json()) if logs.status_code == 200 else 0} dòng")

        manual = client.post("/api/admin/research/reports", headers=headers, json={
            "source_id": source_id,
            "title": "Bao cao thu cong HPG - MUA",
            "pdf_url": f"{base}/report.pdf",
            "symbols": ["HPG"],
            "published_at": "21/11/2026",
        })
        check("Admin: thêm báo cáo thủ công", manual.status_code == 200, manual.text[:160])

        admin_page = client.get("/QuanTri", headers=headers)
        check("Trang /QuanTri vẫn hoạt động (admin)", admin_page.status_code == 200)
        admin_page_blocked = client.get("/QuanTri")
        check("Trang /QuanTri chặn người chưa đăng nhập", admin_page_blocked.status_code == 404)

        page = client.get("/BaoCaoPhanTich")
        check("Trang /BaoCaoPhanTich trả shell", page.status_code == 200 and "main-menu" in page.text)

        stock_block = client.get("/api/research/stock/FPT")
        check("API trang chi tiết cổ phiếu", stock_block.status_code == 200 and "items" in stock_block.json())

    server.shutdown()
    passed = sum(1 for _, ok, _ in checks if ok)
    print(f"\n{passed}/{len(checks)} kiểm tra đạt.")
    return 0 if passed == len(checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
