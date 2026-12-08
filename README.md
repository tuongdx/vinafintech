# VinaFintech Stock Analysis Platform

Du an khoi tao backend FastAPI + frontend HTML/CSS/JS cho he thong phan tich chung khoan VinaFintech.

## 1) Cau truc

- app/: backend API FastAPI
- frontend/: cac trang HTML giao dien va tai nguyen JS/CSS
- main.py: entrypoint cho uvicorn
- .env.example: mau bien moi truong

## 2) Cai dat nhanh

1. Tao virtual environment va kich hoat.
2. Cai dependencies:

   pip install -r requirements.txt

3. Tao file .env tu .env.example va cap nhat DATABASE_URL, SECRET_KEY.
4. Chay backend:

   uvicorn main:app --reload

5. Mo trinh duyet:

- Trang chu: http://localhost:8000/
- Quan tri: http://localhost:8000/frontend/QuanTri.html
- Login: http://localhost:8000/frontend/Login.html

## 3) Endpoint chinh da tao

- Auth: /api/auth/login, /api/auth/register, /api/auth/refresh-token, /api/auth/forgot-password
- Users: /api/users, /api/users/{id}/role, /api/users/{id}/plan
- Stocks: /api/stocks/search, /api/stocks/{symbol}/quote, /api/stocks/{symbol}/history, /api/stocks/{symbol}/financials, /api/stocks/{symbol}/insider-trades, /api/stocks/{symbol}/shareholders, /api/stocks/{symbol}/reports?category=analysis|financial|annual|agm|prospectus, /api/stocks/indices, /api/stocks/filter
- News: /api/news + /pending, /approve, /publish, /reject
- Tickets: /api/tickets + /replies, /assign, /resolve, /close
- FAQs: /api/faqs
- Plans: /api/plans + /{id}/toggle
- Features: /api/features + /free-mode
- Dashboard: /api/dashboard/stats
- Logs: /api/logs
- SEO: /robots.txt, /sitemap.xml; nội dung URL sạch được SSR/prerender (app/services/prerender_service.py)

## 4) Luu y ve du lieu thi truong

Service du lieu nam tai app/services/vnstock_service.py (adapter Simplize).

- Du lieu gia/charts lay tu API cong khai cua Simplize (api2.simplize.vn).
- Neu loi API, he thong tra fallback data de frontend khong vo trang.
- Co cache TTL don gian tai backend de giam tan suat goi.

## 5) Frontend da ket noi API

- frontend/index.html: tim kiem co phieu + chi so
- frontend/StockDetail.html: quote va history
- frontend/Login.html: dang nhap JWT
- frontend/QuanTri.html: dashboard thong ke + danh sach user

## 6) Doi ten thuong hieu trong DB (mot lan)

- TuniX -> VinaFintech, TuniAI -> VinaF AI (chi sua du lieu hien thi: FAQ, ten tac gia bai viet, features, site_name).

```
python scripts/rename_brand.py --dry-run
python scripts/rename_brand.py

# (tuy chon) cap nhat ca lich su chat AI
python scripts/rename_brand.py --include-history
```

Voi production (PostgreSQL Render), dat `DATABASE_URL` truoc khi chay.

## 7) Ke hoach tiep theo de hoan thien production

- Chuyen cache sang Redis that su (hien tai la in-memory TTL)
- Dung Alembic de quan ly migration schema
- Them workflow duyet tin chi tiet hon va audit logs day du
- Tich hop Chart.js/TradingView cho bieu do nen
- Viet unit tests cho services va routers chinh

## 8) Research Center (Bao cao phan tich)

- Menu nguoi dung: /BaoCaoPhanTich (danh sach) va /BaoCaoPhanTich/{id} (chi tiet) — nam giua "Kham pha" va "Lai ngan hang".
- Menu quan tri: /QuanTri -> "Bao cao phan tich" (Tong quan, Nguon, Bao cao, AI Analysis, Lich dong bo, Nhat ky).
- API public: /api/research/stats, /api/research/reports, /api/research/reports/{id}, /api/research/stock/{symbol}, /api/research/sources, /api/research/types, /api/research/symbols.
- API quan tri: /api/admin/research/* (nguon, bao cao, AI, lich dong bo, nhat ky).
- Xu ly nen: app/services/research_scheduler.py — moi nguon kiem tra 2 gio/lan (nguon loi 6 gio/lan), xu ly PDF ngay khi phat hien, AI phan tich sau khi trich xuat xong. KHONG crawl/AI trong HTTP request.
- Bang moi: research_sources, research_reports, research_report_symbols, research_jobs, research_logs.
- Migration: python scripts/migrate_research_center.py (rollback: --down).
- Nguon can cau hinh URL danh sach bao cao trong trang quan tri (mot so website chan bot 403 hoac dung SPA can URL API JSON).
- AI: DEEPSEEK_API_KEY + RESEARCH_AI_* trong .env; ket qua AI phai duoc duyet (ai_approved) moi hien thi cho nguoi dung.
- Kiem thu: python scripts/test_research_center.py (DB tam + HTTP server noi bo, khong goi AI that).

## 9) VinaFintech Analytics (Analytics noi bo)

- Menu quan tri: /QuanTri -> "VinaFintech Analytics" (URL /QuanTri/Analytics), chi Super Admin/Admin.
- API tracking cong khai: /api/analytics/track/pageview, /track/event, /track/batch, /config, /consent.
- API dashboard: /api/admin/analytics/{overview,users,pages,features,events,sources,devices,settings,registry,export}.
- SDK trinh duyet: frontend/assets/analytics-sdk.js (tu dong page view ke ca SPA, batch event, heartbeat 30s, sendBeacon).
- Du lieu luu trong DB cua website (cac bang analytics_*), tong hop theo ngay bang thread nen 15 phut/lan (idempotent).
- Migration: python scripts/migrate_analytics.py (rollback: --down).
- Kiem thu: python scripts/test_analytics.py.
- Tai lieu chi tiet: docs/analytics.md.