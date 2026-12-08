# VinaFintech Analytics

Module analytics nội bộ của VinaFintech: tự thu thập, lưu trữ và thống kê traffic
ngay trong database của website (không dùng Google Analytics / Matomo / dịch vụ ngoài).
Dashboard quản trị: **`/QuanTri/Analytics`** → menu **“VinaFintech Analytics”**.

## 1. Kiến trúc

```
Trình duyệt
  └─ analytics-sdk.js  (page view + event + heartbeat, sendBeacon/fetch, SPA nav)
        │  POST /api/analytics/track/{pageview,event,batch}
        ▼
FastAPI router  app/routers/analytics.py
        │
        ├─ app/services/analytics/tracking.py   ← visitor/session, bot filter, consent,
        │                                          rate limit, allowlist properties, chống trùng
        ▼
SQLAlchemy models  app/models_analytics.py  (bảng analytics_*)
        │
        ├─ app/services/analytics/aggregation.py ← tổng hợp ngày (idempotent) + retention
        │        (thread nền 15 phút/lần, không chạy trong request người dùng)
        ▼
Dashboard Admin  /api/admin/analytics/*  →  QuanTri.html (tab Analytics)
        └─ app/services/analytics/insights.py  (SQL aggregate, không nạp bảng thô)
```

Thành phần:

| Thành phần | Vị trí |
|---|---|
| Models | `app/models_analytics.py` |
| Tracking service | `app/services/analytics/tracking.py` |
| Settings (bảng `settings`, key `analytics_*`) | `app/services/analytics/settings.py` |
| Tổng hợp theo ngày | `app/services/analytics/aggregation.py` |
| Truy vấn dashboard | `app/services/analytics/insights.py` |
| Tiện ích thời gian (Asia/Ho_Chi_Minh) | `app/services/analytics/timeutil.py` |
| API | `app/routers/analytics.py` |
| SDK trình duyệt | `frontend/assets/analytics-sdk.js` |
| Dashboard JS/CSS | `frontend/assets/admin-analytics.{js,css}` |

## 2. Bảng dữ liệu

| Bảng | Vai trò |
|---|---|
| `analytics_visitors` | Visitor (cookie first-party), liên kết `users.id` khi đăng nhập |
| `analytics_sessions` | Phiên (timeout cấu hình, mặc định 30 phút), landing/exit page, source, device |
| `analytics_page_views` | Page view (`event_uuid` unique) |
| `analytics_events` | Manual feature event + `properties` JSON (allowlist) |
| `analytics_daily_stats` | Tổng hợp ngày (unique `stat_date`) |
| `analytics_feature_stats` | Tổng hợp theo feature/danh mục event/ngày |
| `analytics_source_stats` | Tổng hợp nguồn truy cập/ngày |
| `analytics_device_stats` | Tổng hợp thiết bị/trình duyệt/HĐH/ngày |
| `analytics_event_registry` | Registry event (bật/tắt, mô tả) — thêm event không cần bảng mới |

Timestamp lưu **UTC (naive)** giống các bảng hiện có; mọi thống kê quy đổi sang
`Asia/Ho_Chi_Minh` khi hiển thị/tổng hợp.

## 3. Visitor & session

- Visitor ID: cookie first-party `vnf_vid` (UUID, HttpOnly, SameSite=Lax, Secure khi HTTPS,
  hạn 365 ngày). Không dùng IP/fingerprint, không lưu IP.
- Session ID: cookie `vnf_sid`, hết hạn sau `session_timeout_minutes` (mặc định 30) không hoạt động.
- Session mới khi: chưa có cookie, cookie thuộc visitor khác, hoặc phiên cũ đã quá timeout.
- Người dùng đăng nhập: backend tự xác định `user_id` từ token (không nhận `user_id` từ client)
  và gắn vào visitor/session. Lịch sử ẩn danh của **cùng visitor** được hợp nhất khi tính
  “unique visitor” (định danh `u:<user_id>`), không ghi đè dữ liệu cũ và không tạo visitor mới.
- Chống trùng page view: `event_uuid` unique + chặn trùng `(session, page_path)` trong 2 giây
  (bảo vệ trường hợp SSR + JS cùng ghi nhận).

### Định nghĩa chỉ số

| Chỉ số | Cách tính |
|---|---|
| Total visitors | `COUNT(DISTINCT visitor_id)` trong kỳ (theo cookie) |
| Unique visitors | `COUNT(DISTINCT identity)` — `u:<user_id>` nếu visitor đã đăng nhập, ngược lại `v:<visitor_id>` |
| New visitors | Visitor có `first_seen_at` nằm trong kỳ và có page view trong kỳ |
| Returning | `Total − New` (≥ 0) |
| DAU / WAU / MAU | `COUNT(DISTINCT identity)` của 1 / 7 / 30 ngày **tính đến ngày cuối kỳ** (không cộng dồn DAU) |
| Session duration TB | `AVG(sessions.duration_seconds)` |
| Engagement time TB | `AVG(sessions.engagement_duration_seconds)` — từ heartbeat 30s khi tab hiển thị |
| Bounce rate | Tỉ lệ session **không** engaged |
| Engaged session | `page_view_count >= engaged_min_pageviews` **hoặc** `engagement_duration_seconds >= engaged_min_seconds` |
| Feature adoption | `visitor dùng feature / tổng visitor có page view trong cùng kỳ` (mẫu số hiển thị trên UI) |
| Growth rate | So với kỳ trước có cùng độ dài |

## 4. Tracking SDK

`frontend/assets/analytics-sdk.js` đã được nhúng vào mọi trang HTML:

- Tự ghi page view khi tải trang và khi `history.pushState/replaceState/popstate` (SPA).
- Không chạy trong `<iframe>` (tránh đếm trùng giữa shell và trang nhúng).
- Gộp event theo batch (tối đa 10 event / 5 giây), gửi `sendBeacon` khi rời trang,
  fallback `fetch keepalive`.
- Heartbeat 30 giây khi tab hiển thị và có tương tác → đo engagement, không spam server.
- Tôn trọng `DNT`, `Sec-GPC`, cookie `vnf_consent=denied`.

### Ghi event nghiệp vụ

```js
// Trong mã trang, sau thao tác nghiệp vụ có ý nghĩa phân tích:
window.vnfTrack("stock_search", { stock_symbol: "FPT" });
window.vnfTrack("technical_analysis", { stock_symbol: "FPT", timeframe: "1D", indicator_count: 3 });
```

Danh sách event mặc định nằm trong `DEFAULT_EVENTS` (`app/services/analytics/tracking.py`);
event mới hợp lệ (`^[a-z][a-z0-9_]*$`) được tự đăng ký vào registry (tối đa 300 event).
Properties chỉ nhận **allowlist** (`ALLOWED_EVENT_PROPERTIES`), giá trị scalar, tối đa 12 key,
120 ký tự/giá trị — không ghi email/password/token.

### Consent

```js
window.VinaFintechAnalytics.setConsent("denied"); // ngừng tracking ngay trên trình duyệt
```

API: `POST /api/analytics/consent {"status":"granted"|"denied"}`.
Khi bật cấu hình **“Bắt buộc consent”**, server không ghi bất kỳ dữ liệu nào nếu chưa có consent `granted`.

## 5. API

Public (không cần đăng nhập, có rate limit + giới hạn payload 32KB):

| Endpoint | Mô tả |
|---|---|
| `GET /api/analytics/config` | Trạng thái SDK + consent hiện tại |
| `POST /api/analytics/consent` | Lưu consent |
| `POST /api/analytics/track/pageview` | Page view (hoặc heartbeat: `heartbeat=true, engagement_seconds=N`) |
| `POST /api/analytics/track/event` | Manual event |
| `POST /api/analytics/track/batch` | Gộp page view + event (tối đa 20) |

Admin (Bearer token, role `super-admin`/`admin`):

| Endpoint | Mô tả |
|---|---|
| `GET /api/admin/analytics/overview` | KPI + series (visitors/sessions/page views/new–returning) |
| `GET /api/admin/analytics/users` | New/returning/anon/registered, DAU/WAU/MAU, growth |
| `GET /api/admin/analytics/pages` | Top pages (search, sort, pagination) |
| `GET /api/admin/analytics/features` | Feature usage, adoption, growth |
| `GET /api/admin/analytics/events` | Event theo tên/danh mục, properties mẫu |
| `GET /api/admin/analytics/sources` | Nguồn truy cập + top referrer |
| `GET /api/admin/analytics/devices` | Thiết bị/trình duyệt/HĐH + tỉ lệ |
| `GET/PUT /api/admin/analytics/settings` | Cấu hình + trạng thái |
| `POST /api/admin/analytics/aggregate?days_back=7` | Chạy tổng hợp ngay (idempotent) |
| `GET /api/admin/analytics/registry`, `POST`, `PUT /{id}` | Quản lý Event Registry |
| `GET /api/admin/analytics/export?kind=...` | Xuất CSV (overview/pages/features/events/sources/devices) |

Tham số thời gian dùng chung: `preset=today|yesterday|last_7_days|last_30_days|last_90_days|this_month|last_month|custom`
(kèm `from`/`to` khi `custom`, định dạng `YYYY-MM-DD`, tối đa 366 ngày).

## 6. Cấu hình

Biến môi trường (mặc định, có thể ghi đè trong `.env`):

```
ANALYTICS_ENABLED=true
ANALYTICS_TIMEZONE=Asia/Ho_Chi_Minh
ANALYTICS_SESSION_TIMEOUT_MINUTES=30
ANALYTICS_RETENTION_DAYS=365
ANALYTICS_RATE_LIMIT_PER_MIN=240
ANALYTICS_BOT_FILTER_ENABLED=true
ANALYTICS_AGGREGATE_INTERVAL_MINUTES=15
```

Cấu hình runtime (bảng `settings`, key `analytics_*`, sửa trong tab **Cấu hình**):

| Key | Ý nghĩa |
|---|---|
| `enabled` | Bật/tắt toàn bộ tracking |
| `exclude_admin` | Loại trừ traffic tài khoản quản trị |
| `exclude_internal_ips` | Danh sách prefix IP nội bộ (cách nhau bởi dấu phẩy) |
| `session_timeout_minutes` | Timeout phiên |
| `retention_days` | Số ngày giữ dữ liệu thô (số liệu tổng hợp ngày được giữ) |
| `engaged_min_pageviews`, `engaged_min_seconds` | Định nghĩa Engaged session |
| `event_tracking_enabled` | Bật/tắt manual event |
| `bot_filter_enabled` | Bật/tắt lọc bot |
| `consent_required` | Bắt buộc consent trước khi tracking |
| `last_aggregated_at`, `last_aggregated_date` | Trạng thái tổng hợp gần nhất |

## 7. Migration & rollback

```bash
python scripts/migrate_analytics.py        # tạo bảng analytics_* + seed registry
python scripts/migrate_analytics.py --down # rollback (xoá bảng analytics_*)
```

App cũng tự tạo bảng lúc startup qua `ensure_schema()` (SQLAlchemy `create_all`),
nên trên Render không cần chạy tay; script hữu ích cho CI hoặc rollback.

## 8. Kiểm tra tracking

```bash
# Page view ẩn danh
curl -i -X POST http://localhost:8000/api/analytics/track/pageview \
  -H "Content-Type: application/json" \
  -d '{"page_path":"/","page_title":"Trang chủ"}'

# Event nghiệp vụ
curl -i -X POST http://localhost:8000/api/analytics/track/event \
  -H "Content-Type: application/json" \
  -d '{"event_name":"stock_search","properties":{"stock_symbol":"FPT"}}'
```

Trong DevTools Console: `vnfTrack('stock_search', {stock_symbol:'FPT'})` rồi mở
`/QuanTri/Analytics` → tab **Event**. Nếu `recorded: false`, xem trường `reason`
(`consent`, `bot`, `admin`, `disabled`, `duplicate`).

Chạy test tự động (DB tạm, không chạm dữ liệu thật):

```bash
python scripts/test_analytics.py
```

## 9. Hiệu năng & vận hành

- JS SDK ~5KB, `defer`, không chặn render; page view gửi ngay (keepalive), event gộp batch.
- Dashboard chỉ dùng aggregate SQL + index; danh sách có phân trang; không N+1.
- Tổng hợp chạy **thread nền 15 phút/lần** (idempotent, upsert theo ngày), xử lý dữ liệu
  đến muộn bằng cách tổng hợp lại 3 ngày gần nhất và cho phép chạy tay.
- Retention dọn dữ liệu thô trong job nền, không chạy trong request người dùng.
- Không cần Redis/Kafka.

## 10. Riêng tư & bảo mật

- Không lưu IP, password, token, email hay nội dung form; query string bị loại bỏ khi lưu path.
- Cookie first-party HttpOnly; API admin kiểm tra quyền ở backend (401/403), không chỉ ẩn menu.
- Tracking công khai có rate limit theo IP, giới hạn payload và event_uuid chống trùng.
- Tôn trọng DNT/GPC/consent; có cấu hình retention để xoá dữ liệu thô.
- Tài liệu này **không** tuyên bố tuân thủ tuyệt đối mọi quy định pháp lý — cần đánh giá pháp lý riêng.

## 11. Hạn chế đã biết

- Country/geo không được thu thập (không dùng dịch vụ IP ngoài).
- Organic Search nhận diện theo referrer phổ biến; không suy đoán Google Organic khi thiếu referrer.
- Session được đóng bởi job nền; số liệu ngày hiện tại có thể thay đổi đến lần tổng hợp kế tiếp.
