"""Phân tích báo cáo phân tích bằng AI (DeepSeek) — menu "AI Analysis".

Chỉ chạy trong tác vụ nền (sau khi đã trích xuất PDF). Kết quả trả về JSON có cấu trúc
để lưu vào các cột ``ai_*`` của bảng ``research_reports`` và CHỜ admin duyệt
(``ai_approved``) trước khi hiển thị nội dung AI cho người dùng.

Không có ``DEEPSEEK_API_KEY`` → raise ``AiNotConfiguredError`` để UI báo "chưa cấu hình"
thay vì sinh dữ liệu giả.
"""
from __future__ import annotations

import json
import logging
from typing import Any

import httpx

from app.core.config import settings
from app.services.llm_json import parse_llm_json

logger = logging.getLogger("vinafintech.research.ai")


class AiNotConfiguredError(RuntimeError):
    """Chưa cấu hình API key cho AI."""


class AiAnalysisError(RuntimeError):
    """Gọi AI thất bại / trả về dữ liệu không dùng được."""


_SYSTEM_PROMPT = (
    "Bạn là chuyên viên phân tích chứng khoán Việt Nam của VinaFintech. "
    "Đọc báo cáo phân tích do công ty chứng khoán phát hành và trích xuất thông tin "
    "TRUNG THỰC theo đúng nội dung báo cáo. KHÔNG bịa số liệu: nếu báo cáo không nêu, "
    "trả về chuỗi rỗng hoặc null. Trả lời bằng tiếng Việt, chỉ trả JSON hợp lệ."
)

_USER_TEMPLATE = """Phân tích báo cáo dưới đây và trả JSON đúng schema:
{{
  "summary": "tóm tắt 3-5 câu",
  "investment_thesis": "luận điểm đầu tư",
  "growth_drivers": "động lực tăng trưởng",
  "business_results": "kết quả kinh doanh",
  "financial_forecast": "dự phóng tài chính (doanh thu/lợi nhuận nếu có)",
  "valuation": "định giá (P/E, P/B, giá mục tiêu, upside nếu có)",
  "risks": "rủi ro",
  "conclusion": "kết luận của báo cáo",
  "recommendation": "MUA | KHẢ QUAN | NẮM GIỮ | BÁN | KHÔNG KHUYẾN NGHỊ | KHÁC (theo báo cáo)",
  "target_price": 45000 hoặc null (VND/cp),
  "analyst": "tên chuyên viên phân tích nếu có",
  "symbols": ["FPT"],
  "report_type": "company|update|initiation|sector|macro|strategy|technical|other"
}}

Thông tin báo cáo:
- Tiêu đề: {title}
- Công ty chứng khoán: {source}
- Ngày phát hành: {published}
- Mã dự kiến: {symbols}

Nội dung:
{content}
"""


def estimate_cost(tokens_in: int, tokens_out: int) -> float:
    return round(
        (tokens_in / 1_000_000) * float(settings.research_ai_cost_in_per_mtok or 0)
        + (tokens_out / 1_000_000) * float(settings.research_ai_cost_out_per_mtok or 0),
        6,
    )


def analyze_text(*, title: str, source_name: str, published: str, symbols: list[str], content: str) -> dict[str, Any]:
    """Gọi DeepSeek → dict kết quả phân tích (kèm token & chi phí ước tính)."""
    if not (settings.deepseek_api_key or "").strip():
        raise AiNotConfiguredError("Chưa cấu hình DEEPSEEK_API_KEY trên server.")
    if not (content or "").strip():
        raise AiAnalysisError("Báo cáo chưa có nội dung để phân tích.")

    max_chars = max(2000, int(settings.research_ai_max_chars or 18000))
    prompt = _USER_TEMPLATE.format(
        title=(title or "")[:500],
        source=source_name or "",
        published=published or "",
        symbols=", ".join(symbols or []),
        content=(content or "")[:max_chars],
    )
    payload = {
        "model": settings.deepseek_model,
        "messages": [
            {"role": "system", "content": _SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        "temperature": 0.2,
        "max_tokens": 2600,
        "response_format": {"type": "json_object"},
    }
    headers = {
        "Authorization": f"Bearer {settings.deepseek_api_key}",
        "Content-Type": "application/json",
    }
    url = str(settings.deepseek_base_url or "https://api.deepseek.com").rstrip("/") + "/chat/completions"
    try:
        with httpx.Client(timeout=httpx.Timeout(120.0, connect=15.0)) as client:
            resp = client.post(url, json=payload, headers=headers)
    except httpx.HTTPError as exc:
        raise AiAnalysisError(f"Không gọi được AI: {exc}") from exc
    if resp.status_code >= 400:
        detail = resp.text[:300]
        raise AiAnalysisError(f"AI trả HTTP {resp.status_code}: {detail}")

    try:
        body = resp.json()
        message = body["choices"][0]["message"]["content"]
    except Exception as exc:  # noqa: BLE001
        raise AiAnalysisError("Phản hồi AI không đúng định dạng.") from exc

    try:
        data = parse_llm_json(message)
    except ValueError as exc:
        raise AiAnalysisError(str(exc)) from exc

    usage = body.get("usage") or {}
    tokens_in = int(usage.get("prompt_tokens") or 0)
    tokens_out = int(usage.get("completion_tokens") or 0)

    def _text(key: str, limit: int = 6000) -> str:
        value = data.get(key)
        if value is None:
            return ""
        if isinstance(value, (list, dict)):
            value = json.dumps(value, ensure_ascii=False)
        return str(value).strip()[:limit]

    target_price = data.get("target_price")
    try:
        target_price = float(target_price) if target_price not in (None, "", "null") else None
    except (TypeError, ValueError):
        target_price = None

    symbols_out: list[str] = []
    raw_symbols = data.get("symbols")
    if isinstance(raw_symbols, str):
        raw_symbols = [s for s in raw_symbols.replace(";", ",").split(",")]
    if isinstance(raw_symbols, list):
        for sym in raw_symbols:
            sym = str(sym or "").strip().upper()
            if sym and sym.isalnum() and len(sym) <= 10 and sym not in symbols_out:
                symbols_out.append(sym)

    return {
        "summary": _text("summary"),
        "thesis": _text("investment_thesis"),
        "growth_drivers": _text("growth_drivers"),
        "business_results": _text("business_results"),
        "forecast": _text("financial_forecast"),
        "valuation": _text("valuation"),
        "risks": _text("risks"),
        "conclusion": _text("conclusion"),
        "recommendation": _text("recommendation", 50),
        "target_price": target_price,
        "analyst": _text("analyst", 200),
        "symbols": symbols_out,
        "report_type": _text("report_type", 30),
        "model": str(body.get("model") or settings.deepseek_model),
        "tokens_in": tokens_in,
        "tokens_out": tokens_out,
        "cost_usd": estimate_cost(tokens_in, tokens_out),
    }
