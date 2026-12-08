from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    app_name: str = "VinaFintech API"
    app_env: str = "development"
    api_prefix: str = "/api"

    database_url: str = "sqlite:///./vinafintech.db"
    secret_key: str = "change_me_in_production"
    algorithm: str = "HS256"

    vnstock_api_key: str = ""
    redis_url: str = ""
    frontend_dir: str = "frontend"

    # Auth / token
    access_token_expire_minutes: int = 60
    # Refresh token = "vé nhớ đăng nhập". Phiên sống tới khi người dùng TỰ ĐĂNG XUẤT
    # (đăng xuất thu hồi token trong bảng revoked_tokens) hoặc xoá dữ liệu trình duyệt.
    # Dùng 100 năm thay cho "vô hạn" để JWT vẫn có `exp` hợp lệ.
    refresh_token_expire_minutes: int = 60 * 24 * 365 * 100
    reset_token_expire_minutes: int = 30
    # Frontend public URL (dùng cho redirect OAuth & link reset)
    frontend_url: str = "http://localhost:8000"

    # SMTP (gửi email reset password / xác thực)
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_user: str = ""
    smtp_password: str = ""
    smtp_from: str = "no-reply@tunix.vn"
    smtp_use_tls: bool = True

    # OAuth Google
    google_client_id: str = ""
    google_client_secret: str = ""
    google_redirect_uri: str = ""

    # OAuth Facebook (Meta) — sắp ra mắt, để trống = vô hiệu hoá
    facebook_client_id: str = ""
    facebook_client_secret: str = ""
    facebook_redirect_uri: str = ""

    # Rate limit đăng nhập (chống brute-force) — in-memory
    login_rate_limit_minutes: int = 15
    login_rate_limit_max: int = 10

    # Xác thực email
    email_verification_expire_minutes: int = 60 * 24  # 24 giờ
    resend_verification_cooldown_seconds: int = 60  # cooldown gửi lại email xác thực
    # APP_URL — link xác thực/đặt lại mật khẩu; nếu trống sẽ dùng FRONTEND_URL
    app_url: str = ""

    # VinaF AI (DeepSeek) — Phase 1 AI Chat
    deepseek_api_key: str = ""
    deepseek_base_url: str = "https://api.deepseek.com"
    deepseek_model: str = "deepseek-chat"
    ai_chat_max_turns: int = 8
    ai_chat_max_tokens: int = 4096
    ai_rate_limit_minutes: int = 5
    ai_rate_limit_max: int = 30

    # Gói hội viên (2 gói) & hạn mức miễn phí theo tháng
    membership_monthly_price: int = 99000
    membership_yearly_price: int = 999000
    free_ai_questions_month: int = 1
    free_ai_new_chats_month: int = 2

    # Trung tâm cảnh báo (Alert Center) — Support/Resistance + phát hiện tín hiệu
    alert_near_support_threshold: float = 0.03    # % gần vùng hỗ trợ để cảnh báo (3%)
    alert_near_resistance_threshold: float = 0.03  # % gần vùng kháng cự để cảnh báo (3%)
    alert_cooldown_hours: int = 24                # chống spam: không gửi lặp cùng vùng trong N giờ
    alert_unusual_move_pct: float = 3.0           # biến động giá % coi là bất thường (asset events)
    alert_rsi_overbought: float = 70.0
    alert_rsi_oversold: float = 30.0
    alert_history_period: str = "1y"              # khung dữ liệu để tính vùng S/R
    asset_event_window_days: int = 183            # chỉ lấy sự kiện tài sản sắp tới / trong ~6 tháng gần
    asset_event_upcoming_universe: int = 150      # số mã quét DỰ PHÒNG khi nguồn toàn thị trường lỗi
    asset_event_upcoming_ttl: int = 86400         # cache lịch sự kiện (giây) — snapshot làm mới mỗi ngày
    asset_event_refresh_hour: int = 12            # giờ VN dựng lại lịch sự kiện toàn thị trường (12h trưa)

    # Block "Cơ hội mới" (trang chủ) — snapshot theo dữ liệu thị trường, làm mới 12h trưa mỗi ngày
    home_opportunity_ttl: int = 86400             # cache snapshot "Cơ hội mới" (giây)
    home_opportunity_refresh_hour: int = 12       # giờ VN dựng lại snapshot "Cơ hội mới" (12h trưa)

    # ============================================================
    # VinaFintech Analytics (module analytics nội bộ — /admin/analytics)
    # Giá trị dưới đây là MẶC ĐỊNH; admin có thể đổi trong màn hình
    # "VinaFintech Analytics" (lưu ở bảng settings, key `analytics_*`).
    # ============================================================
    analytics_enabled: bool = True
    analytics_timezone: str = "Asia/Ho_Chi_Minh"
    analytics_session_timeout_minutes: int = 30
    analytics_retention_days: int = 365
    analytics_rate_limit_per_min: int = 240
    analytics_bot_filter_enabled: bool = True
    # Chu kỳ chạy tổng hợp nền (phút) — job nhẹ, idempotent, chạy trong thread riêng.
    analytics_aggregate_interval_minutes: int = 15

    # Block "Báo cáo" (trang chi tiết cổ phiếu, nguồn cafef.vn) — cache 1 giờ, tự nạp lại
    # theo yêu cầu; NGOÀI RA dựng lại toàn bộ vào 12h trưa (giờ VN) hằng ngày.
    report_refresh_hour: int = 12                 # giờ VN dựng lại cache báo cáo (12h trưa)

    # Bộ lọc "cổ phiếu giao dịch được" — VỐN HOÁ LỚN + THANH KHOẢN đủ để nhà đầu tư giao dịch
    # hằng ngày. Áp dụng cho MỌI block lấy mã từ toàn thị trường: Market Radar (trang chủ),
    # VinaFintech Market Radar (trang Thị trường), Khám phá theo chiến lược + Xếp hạng VinaFintech
    # (trang Khám phá), "Cơ hội mới" (trang chủ) và universe quét của trang Tín hiệu.
    stock_min_market_cap: float = 1e12            # vốn hoá tối thiểu (VND) — 1.000 tỷ
    stock_min_liquidity_ty: float = 10.0          # GTGD tối thiểu (tỷ VND/phiên, TB 10 phiên)

    # Tỷ giá ngoại tệ (Tiện ích) — nhà cung cấp có thể đổi qua ENV mà không sửa code
    exchange_rate_api_url: str = "https://open.er-api.com/v6/latest/USD"  # {apikey} chèn nếu có
    exchange_rate_api_key: str = ""               # trống = miễn phí không cần key
    exchange_cache_ttl: int = 3600                # cache tỷ giá (giây) — tránh gọi API ngoài mỗi lần nhập

    # --- Research Center (Báo cáo phân tích) ---
    # Bật/tắt đồng bộ tự động + AI; có thể đổi từ trang quản trị (bảng settings).
    research_auto_sync_enabled: bool = True
    research_ai_enabled: bool = True
    research_ai_max_chars: int = 18000       # số ký tự báo cáo gửi cho AI (kiểm soát chi phí)
    # Đơn giá ước tính (USD / 1 triệu token) — CHỈ để hiển thị chi phí, đổi theo bảng giá thực tế.
    research_ai_cost_in_per_mtok: float = 0.27
    research_ai_cost_out_per_mtok: float = 1.10

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", case_sensitive=False)


settings = Settings()
