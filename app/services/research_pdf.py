"""Tải & trích xuất nội dung báo cáo phân tích (PDF / HTML / OCR dự phòng).

Dùng chung cho Research Center:
- ``fetch_bytes``: tải file/trang với User-Agent thật, chặn file quá lớn.
- ``extract_pdf_text``: trích văn bản bằng pypdf; nếu PDF là bản scan (rất ít chữ) và
  máy có Tesseract + pdf2image thì OCR dự phòng.
- ``extract_html_text``: bỏ menu/quảng cáo, lấy phần nội dung trang báo cáo HTML.
- ``guess_*``: suy ra khuyến nghị / giá mục tiêu / mã cổ phiếu từ văn bản.

KHÔNG gọi mạng ở request HTTP của người dùng — chỉ dùng trong tác vụ nền.
"""
from __future__ import annotations

import hashlib
import io
import logging
import re
import shutil
import time
from functools import lru_cache

import httpx

logger = logging.getLogger("vinafintech.research.pdf")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/124.0 Safari/537.36 VinaFintechResearchBot/1.0"
)
MAX_DOWNLOAD_BYTES = 30 * 1024 * 1024  # 30MB / file
MAX_TEXT_CHARS = 400_000
# Số lần thử lại khi gặp lỗi mạng tạm thời (timeout / mất kết nối) + độ trễ tăng dần.
FETCH_RETRIES = 2
FETCH_RETRY_BACKOFF_SECONDS = 2.0

# ---------------------------------------------------------------------------
# Tải dữ liệu
# ---------------------------------------------------------------------------


class FetchError(RuntimeError):
    """Lỗi tải nguồn (mạng, HTTP status, file quá lớn...)."""


def fetch_bytes(url: str, *, timeout: float = 40.0, max_bytes: int = MAX_DOWNLOAD_BYTES,
                retries: int = FETCH_RETRIES) -> bytes:
    """Tải URL → bytes. Raise FetchError kèm thông điệp tiếng Việt dễ hiểu.

    Lỗi mạng tạm thời (hết thời gian tải, mất kết nối) được thử lại với độ trễ tăng dần
    để không hỏng cả tác vụ crawl khi website nguồn phản hồi chậm trong chốc lát.
    """
    if not str(url or "").strip():
        raise FetchError("URL rỗng")
    headers = {
        "User-Agent": USER_AGENT,
        "Accept": "text/html,application/xhtml+xml,application/pdf,*/*;q=0.8",
        "Accept-Language": "vi,en;q=0.8",
    }
    last_error: Exception | None = None
    for attempt in range(retries + 1):
        if attempt:
            time.sleep(FETCH_RETRY_BACKOFF_SECONDS * attempt)
        try:
            with httpx.Client(timeout=httpx.Timeout(timeout, connect=15.0), follow_redirects=True, headers=headers) as client:
                with client.stream("GET", url) as resp:
                    if resp.status_code >= 400:
                        raise FetchError(f"HTTP {resp.status_code} khi tải {url}")
                    length = resp.headers.get("content-length")
                    if length and length.isdigit() and int(length) > max_bytes:
                        raise FetchError(f"File quá lớn ({(int(length) / 1048576):.1f}MB > {max_bytes // 1048576}MB)")
                    buf = bytearray()
                    for chunk in resp.iter_bytes(65536):
                        buf.extend(chunk)
                        if len(buf) > max_bytes:
                            raise FetchError(f"File vượt quá giới hạn {max_bytes // 1048576}MB")
                    return bytes(buf)
        except FetchError:
            raise
        except httpx.TransportError as exc:
            # Timeout / mất kết nối → thử lại; HTTP 4xx/5xx đã raise FetchError ở trên.
            last_error = exc
            logger.warning("Tải %s lỗi tạm thời (lần %d/%d): %s — thử lại",
                           url, attempt + 1, retries + 1, exc)
        except httpx.HTTPError as exc:
            raise FetchError(f"Không tải được {url}: {exc}") from exc
    if isinstance(last_error, httpx.TimeoutException):
        raise FetchError(f"Hết thời gian tải {url}") from last_error
    raise FetchError(f"Không tải được {url}: {last_error}") from last_error


def sha256_hex(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


# ---------------------------------------------------------------------------
# PDF
# ---------------------------------------------------------------------------


def _clean_text(text: str) -> str:
    text = (text or "").replace("\x00", " ")
    # Nối từ bị ngắt dòng kiểu "doanh\nnghiệp" chỉ khi dòng quá ngắn (tiêu đề/cột bảng)
    text = re.sub(r"[ \t]+\n", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    text = re.sub(r"[ \t]{2,}", " ", text)
    return text.strip()[:MAX_TEXT_CHARS]


def _ocr_pdf(data: bytes) -> str:
    """OCR dự phòng. Trả "" nếu máy không có Tesseract/pdf2image."""
    if not shutil.which("tesseract"):
        return ""
    try:
        from pdf2image import convert_from_bytes  # type: ignore
        import pytesseract  # type: ignore
    except Exception:
        return ""
    try:
        pages = convert_from_bytes(data, dpi=200, fmt="png")
        parts = [pytesseract.image_to_string(page, lang="vie+eng") for page in pages[:40]]
        return _clean_text("\n".join(parts))
    except Exception:  # noqa: BLE001 — OCR lỗi thì thôi, không làm hỏng job
        logger.warning("OCR PDF thất bại", exc_info=False)
        return ""


def extract_pdf_text(data: bytes) -> tuple[str, int, str, bool]:
    """Trả về (text, số trang, engine, đã_ocr)."""
    try:
        from pypdf import PdfReader
    except Exception as exc:  # pragma: no cover — pypdf nằm trong requirements
        raise RuntimeError("Thiếu thư viện pypdf để đọc PDF") from exc

    try:
        reader = PdfReader(io.BytesIO(data))
        if getattr(reader, "is_encrypted", False):
            try:
                reader.decrypt("")
            except Exception:  # noqa: BLE001
                pass
        pages = len(reader.pages)
        parts: list[str] = []
        for page in reader.pages[:400]:
            try:
                parts.append(page.extract_text() or "")
            except Exception:  # noqa: BLE001 — 1 trang lỗi không làm hỏng cả file
                continue
        text = _clean_text("\n".join(parts))
    except Exception as exc:  # noqa: BLE001
        raise RuntimeError(f"Không đọc được PDF: {exc}") from exc

    if len(text) < 120:
        ocr_text = _ocr_pdf(data)
        if len(ocr_text) > len(text):
            return ocr_text, pages, "tesseract-ocr", True
    return text, pages, "pypdf", False


# ---------------------------------------------------------------------------
# HTML
# ---------------------------------------------------------------------------

_BOILERPLATE_SELECTORS = (
    "script", "style", "noscript", "nav", "header", "footer", "aside", "form",
    "iframe", "svg", ".menu", ".navbar", ".header", ".footer", ".sidebar",
    ".breadcrumb", ".cookie", ".ads", ".advertisement",
)


def extract_html_text(html: str, title: str = "") -> str:
    """Lấy phần nội dung chính của 1 trang HTML (báo cáo dạng web)."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html or "", "html.parser")
    for tag in soup(_BOILERPLATE_SELECTORS):
        try:
            tag.decompose()
        except Exception:  # noqa: BLE001
            pass
    root = soup.find("article") or soup.find("main") or soup.body or soup
    text = root.get_text("\n", strip=True) if root else ""
    if title and title not in text:
        text = f"{title}\n{text}"
    return _clean_text(text)


# ---------------------------------------------------------------------------
# Suy đoán metadata từ văn bản
# ---------------------------------------------------------------------------

_RECOMMENDATION_PATTERNS: tuple[tuple[str, str], ...] = (
    ("MUA", r"\b(mua|mua vao|outperform|buy|khuyen nghi mua)\b"),
    ("KHẢ QUAN", r"\b(kha quan|positive|tang ti trong)\b"),
    ("NẮM GIỮ", r"\b(nam giu|giu|hold|trung lap|neutral)\b"),
    ("BÁN", r"\b(ban|sell|underperform|khuyen nghi ban)\b"),
)


def _ascii_lower(text: str) -> str:
    import unicodedata

    value = (text or "").replace("đ", "d").replace("Đ", "D")
    value = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in value if not unicodedata.combining(ch)).lower()


def guess_recommendation(text: str) -> str:
    """Suy ra khuyến nghị (chỉ điền khi tài liệu nêu rõ)."""
    sample = _ascii_lower(text[:20000])
    for label, pattern in _RECOMMENDATION_PATTERNS:
        if re.search(pattern, sample):
            return label
    return ""


_PRICE_RE = re.compile(
    r"gia\s+(?:muc\s+tieu|target|ky\s+vong)[^\d]{0,40}([\d][\d.,]{2,})",
    re.IGNORECASE,
)


def _parse_localized_number(raw: str) -> float | None:
    """'45.000' → 45000 · '45,5' → 45.5 · '1.234,56' → 1234.56 · '45,000' → 45000."""
    raw = (raw or "").strip()
    if not raw:
        return None
    if "." in raw and "," in raw:
        raw = raw.replace(".", "").replace(",", ".") if raw.rfind(",") > raw.rfind(".") else raw.replace(",", "")
    elif "," in raw:
        head, _, tail = raw.rpartition(",")
        raw = raw.replace(",", "") if len(tail) == 3 else f"{head.replace(',', '')}.{tail}"
    elif raw.count(".") > 1:
        raw = raw.replace(".", "")
    else:
        head, _, tail = raw.rpartition(".")
        if tail and len(tail) == 3 and len(head) <= 3:
            raw = raw.replace(".", "")  # '45.000' = 45 nghìn, không phải 45.0
    try:
        return float(raw)
    except ValueError:
        return None


def guess_target_price(text: str) -> float | None:
    """Tìm 'giá mục tiêu 45.000' → 45000. Bỏ qua giá trị vô lý."""
    sample = _ascii_lower(text[:30000])
    for match in _PRICE_RE.finditer(sample):
        value = _parse_localized_number(match.group(1))
        if value is not None and 100 <= value <= 5_000_000:
            return round(value, 2)
    return None


@lru_cache(maxsize=1)
def _known_symbols() -> frozenset[str]:
    try:
        from app.services.vnstock_service import _load_base_symbol_directory

        rows = _load_base_symbol_directory()
        return frozenset(
            str(row.get("symbol") or "").strip().upper()
            for row in rows
            if str(row.get("symbol") or "").strip()
        )
    except Exception:  # noqa: BLE001 — không có directory thì vẫn chạy với danh sách rỗng
        return frozenset()


_SYMBOL_RE = re.compile(r"(?<![A-Za-z0-9])([A-Z]{3})(?![A-Za-z0-9])")
_SYMBOL_STOPWORDS = {
    "BCT", "BCTC", "CTCP", "EPS", "GDP", "HNX", "HOSE", "IPO", "LN", "NAV", "PE",
    "ROE", "ROA", "TP", "TT", "USD", "VND", "UPC", "UPCOM", "VSD", "ETF", "CPI",
}


def extract_symbols(title: str, text: str = "", limit: int = 8) -> list[str]:
    """Lấy mã cổ phiếu xuất hiện trong tiêu đề/nội dung (đối chiếu danh mục mã thật)."""
    known = _known_symbols()
    candidates: list[str] = []
    for source in (title or "", (text or "")[:60000]):
        for sym in _SYMBOL_RE.findall(source):
            if sym in _SYMBOL_STOPWORDS:
                continue
            if known and sym not in known:
                continue
            if sym not in candidates:
                candidates.append(sym)
            if len(candidates) >= limit:
                return candidates
    # Không khớp danh mục (DB offline) → vẫn lấy mã trong TIÊU ĐỀ nếu đứng cạnh từ khoá báo cáo
    if not candidates and title:
        candidates = [s for s in _SYMBOL_RE.findall(title) if s not in _SYMBOL_STOPWORDS][:limit]
    return candidates
