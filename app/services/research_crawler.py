"""Thu thập báo cáo phân tích từ website công ty chứng khoán (Source Registry + crawler).

Luồng: ``parse_listing(source)`` → ``ingest_candidates`` (tạo ResearchReport) →
``process_report`` (tải PDF/HTML, trích văn bản, suy metadata) → AI phân tích chạy sau
(app/services/research_ai.py). Toàn bộ chạy trong TÁC VỤ NỀN, không chạy trong request.

Nguồn được cấu hình trong DB (bảng ``research_sources``) nên thêm/sửa nguồn không cần deploy:
- ``crawler_type="html"``: tải trang danh sách, lấy thẻ <a> (có thể giới hạn bằng
  ``link_selector`` CSS, VD ``.report-list``) rồi tự duyệt các TRANG KẾ TIẾP qua
  ``<link rel="next">`` / nút phân trang. Site render phân trang bằng JS (nút trang không
  có href) được tự dò tham số ``?page=N`` và kiểm chứng bằng nội dung. Tuỳ chọn trong
  ``crawler_config``: ``max_pages`` (mặc định 50), ``max_candidates`` (mặc định 500) và
  ``page_url_template`` (VD ``https://site/bao-cao/page/{page}``) cho site không có link next.
- ``crawler_type="rss"``: đọc feed RSS/Atom.
- ``crawler_type="json"``: gọi API JSON; ``crawler_config`` ánh xạ đường dẫn trường
  (VD ``{"item_path": "data", "title_field": "title", "url_field": "fileUrl"}``).
- ``crawler_type="manual"``: không crawl; admin thêm báo cáo thủ công.
"""
from __future__ import annotations

import json
import logging
import re
import time
import unicodedata
from datetime import datetime
from urllib.parse import parse_qsl, urlencode, urljoin, urlparse, urlunparse

from sqlalchemy.orm import Session

from app.models import ResearchLog, ResearchReport, ResearchReportBlocklist, ResearchReportSymbol, ResearchSource
from app.services import research_pdf, research_slug

logger = logging.getLogger("vinafintech.research.crawler")

# Trần an toàn cho 1 lần crawl: số ứng viên thu được và số trang danh sách tải về.
MAX_CANDIDATES = 500
MAX_PAGES = 50
# Số trang liên tiếp không có báo cáo mới thì dừng phân trang (đồng bộ tăng dần).
EMPTY_PAGE_STOP_THRESHOLD = 2
# Nghỉ ngắn giữa các trang để không bắn quá nhanh vào website nguồn.
PAGE_FETCH_DELAY_SECONDS = 0.2

REPORT_TYPES: dict[str, str] = {
    "company": "Phân tích doanh nghiệp",
    "update": "Báo cáo cập nhật",
    "initiation": "Báo cáo khởi tạo",
    "sector": "Báo cáo ngành",
    "macro": "Báo cáo vĩ mô",
    "strategy": "Chiến lược thị trường",
    "technical": "Phân tích kỹ thuật",
    "other": "Báo cáo khác",
}

_TYPE_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("macro", ("vi mo", "kinh te vi mo", "macro")),
    ("sector", ("nganh", "sector")),
    ("technical", ("ky thuat", "technical", "phan tich ky thuat")),
    ("strategy", ("chien luoc", "strategy", "danh muc")),
    ("initiation", ("khoi tao", "initiation", "lan dau")),
    ("update", ("cap nhat", "update", "ket qua kinh doanh", "kqkd")),
)


def ascii_lower(text: str) -> str:
    value = (text or "").replace("đ", "d").replace("Đ", "D")
    value = unicodedata.normalize("NFKD", value)
    return "".join(ch for ch in value if not unicodedata.combining(ch)).lower()


def infer_report_type(title: str, default: str = "company") -> str:
    sample = ascii_lower(title)
    for key, words in _TYPE_KEYWORDS:
        if any(word in sample for word in words):
            return key
    return default if default in REPORT_TYPES else "company"


_DATE_RE = re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-](\d{4})\b")
_ISO_DATE_RE = re.compile(r"\b(\d{4})-(\d{2})-(\d{2})")


def parse_date(text: str) -> datetime | None:
    """Lấy ngày phát hành đầu tiên trong chuỗi (dd/mm/yyyy hoặc yyyy-mm-dd)."""
    sample = str(text or "")
    match = _DATE_RE.search(sample)
    if match:
        day, month, year = (int(part) for part in match.groups())
        try:
            return datetime(year, month, day)
        except ValueError:
            return None
    match = _ISO_DATE_RE.search(sample)
    if match:
        try:
            return datetime(*(int(part) for part in match.groups()))
        except ValueError:
            return None
    return None


# ---------------------------------------------------------------------------
# Parse danh sách báo cáo
# ---------------------------------------------------------------------------


def _decode(raw: bytes) -> str:
    for encoding in ("utf-8", "utf-8-sig", "windows-1258", "latin-1"):
        try:
            return raw.decode(encoding)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _absolute(href: str, base: str) -> str:
    href = (href or "").strip()
    if not href or href.startswith(("javascript:", "mailto:", "#")):
        return ""
    return urljoin(base, href)


def _row_text(anchor) -> str:
    """Text của dòng chứa link (để lấy ngày phát hành/analyst gần link)."""
    parent = anchor
    for _ in range(3):
        if parent.parent is None:
            break
        parent = parent.parent
        text = parent.get_text(" ", strip=True)
        if len(text) > len(anchor.get_text(" ", strip=True)) + 8:
            return text[:400]
    return anchor.get_text(" ", strip=True)


def _crawler_config(source: ResearchSource) -> dict:
    """Đọc ``crawler_config`` (JSON tuỳ chọn của nguồn); sai định dạng → {}."""
    try:
        cfg = json.loads(source.crawler_config or "{}")
    except json.JSONDecodeError:
        return {}
    return cfg if isinstance(cfg, dict) else {}


def _positive_int(value, default: int) -> int:
    try:
        number = int(value)
    except (TypeError, ValueError):
        return default
    return number if number > 0 else default


def parse_listing(source: ResearchSource, *, known_urls: set[str] | None = None,
                  max_pages: int | None = None) -> list[dict]:
    """Tải trang danh sách của nguồn → danh sách ứng viên báo cáo.

    Với ``crawler_type="html"``, crawler duyệt lần lượt các trang kế tiếp (pagination)
    để lấy nhiều báo cáo nhất có thể. ``known_urls`` = URL đã có trong DB giúp dừng sớm
    khi tới trang đã thu thập hết; ``max_pages`` ghi đè giới hạn số trang (dùng cho
    tác vụ "kiểm tra nguồn").
    """
    crawler_type = (source.crawler_type or "html").lower()
    if crawler_type == "manual":
        return []
    if not (source.listing_url or "").strip():
        raise research_pdf.FetchError("Nguồn chưa cấu hình URL danh sách báo cáo")

    if crawler_type == "rss":
        return _parse_rss(_decode(research_pdf.fetch_bytes(source.listing_url)), source)
    if crawler_type == "json":
        return _parse_json(_decode(research_pdf.fetch_bytes(source.listing_url)), source)
    return _parse_html_series(source, known_urls=known_urls, max_pages=max_pages)


def _same_site(candidate: str, base: str) -> bool:
    left, right = urlparse(candidate), urlparse(base)
    return left.scheme in ("http", "https") and (left.netloc or "").lower() == (right.netloc or "").lower()


def _next_page_url(template: str, detected: str, page: int, base_url: str) -> str:
    """URL trang kế tiếp: ưu tiên ``page_url_template``, sau đó tới link tìm thấy trong HTML."""
    if template:
        return _absolute(template.replace("{page}", str(page + 1)), base_url)
    if detected and _same_site(detected, base_url):
        return detected
    if detected:
        logger.warning("Bỏ qua link trang kế tiếp khác tên miền: %s", detected)
    return ""


def _page_query_url(url: str, page: int, param: str = "page") -> str:
    """Thêm/ghi đè tham số phân trang (``?page=N``) vào URL danh sách."""
    parts = urlparse(url)
    query = [(key, value) for key, value in parse_qsl(parts.query, keep_blank_values=True)
             if key.lower() != param]
    query.append((param, str(page)))
    return urlunparse(parts._replace(query=urlencode(query)))


def _parse_html_series(source: ResearchSource, *, known_urls: set[str] | None = None,
                       max_pages: int | None = None) -> list[dict]:
    """Duyệt các trang danh sách của nguồn HTML tới khi hết trang hoặc chạm giới hạn.

    Dừng khi: không còn link trang kế tiếp, chạm ``max_pages``/``max_candidates``, trang
    kế tiếp lỗi tải (giữ kết quả các trang trước) hoặc gặp ``EMPTY_PAGE_STOP_THRESHOLD``
    trang liên tiếp không có báo cáo mới.

    Site phân trang bằng JavaScript (không có href, VD Next.js ``?page=N``): tự dò tham số
    ``page`` rồi kiểm chứng bằng nội dung — chỉ tiếp tục khi trang kế tiếp có báo cáo mới.
    """
    cfg = _crawler_config(source)
    page_limit = _positive_int(max_pages if max_pages is not None else cfg.get("max_pages"), MAX_PAGES)
    candidate_limit = _positive_int(cfg.get("max_candidates"), MAX_CANDIDATES)
    template = str(cfg.get("page_url_template") or "").strip()
    base_url = (source.listing_url or "").strip()
    known = {str(url) for url in (known_urls or ()) if url}

    candidates: list[dict] = []
    seen: set[str] = set()
    visited: set[str] = set()
    empty_streak = 0
    probe_param = ""
    url = base_url
    page = 1
    while url and page <= page_limit:
        key = url.split("#", 1)[0]
        if key in visited:  # chống vòng lặp vô hạn khi site trả mãi một trang
            logger.warning("Nguồn %s: URL trang danh sách bị lặp (%s) — dừng phân trang", source.code, key)
            break
        visited.add(key)
        if page > 1:
            time.sleep(PAGE_FETCH_DELAY_SECONDS)
        try:
            page_html = _decode(research_pdf.fetch_bytes(url))
        except research_pdf.FetchError as exc:
            if page == 1:
                raise
            logger.warning("Nguồn %s: dừng phân trang ở trang %d — %s", source.code, page, exc)
            break

        page_items, detected_next, pagination_numbers = _parse_html_page(page_html, source, page_url=url)
        fresh = 0
        for item in page_items:
            if item["url"] in seen:
                continue
            seen.add(item["url"])
            candidates.append(item)
            if item["url"] not in known:
                fresh += 1
        if len(candidates) >= candidate_limit:
            logger.info("Nguồn %s: đạt giới hạn %d ứng viên — dừng phân trang", source.code, candidate_limit)
            break
        if not page_items:
            break
        if fresh == 0:
            empty_streak += 1
            if empty_streak >= EMPTY_PAGE_STOP_THRESHOLD:
                logger.info("Nguồn %s: %d trang liên tiếp không có báo cáo mới — dừng phân trang",
                            source.code, empty_streak)
                break
        else:
            empty_streak = 0

        url = _next_page_url(template, detected_next, page, base_url)
        if not url and not template:
            if probe_param:
                url = _page_query_url(base_url, page + 1, probe_param)
            elif page == 1 and len(pagination_numbers) > 1:
                # Phân trang render bằng JS (không href) → thử ?page=2, nội dung sẽ xác nhận.
                probe_param = "page"
                url = _page_query_url(base_url, 2, probe_param)
                logger.info("Nguồn %s: thử phân trang bằng tham số ?%s=N", source.code, probe_param)
        page += 1

    return candidates[:candidate_limit]


def _candidate(url: str, title: str, source: ResearchSource, extra_text: str = "") -> dict | None:
    title = re.sub(r"\s+", " ", (title or "").strip())
    if not url or len(title) < 8:
        return None
    is_pdf = urlparse(url).path.lower().endswith(".pdf")
    return {
        "title": title[:500],
        "url": url,
        "pdf_url": url if is_pdf else "",
        "published_at": parse_date(extra_text) or parse_date(title),
        "report_type": infer_report_type(title, source.default_report_type or "company"),
    }


_TITLE_KEYWORDS = (
    "bao cao", "phan tich", "cap nhat", "khoi tao", "chien luoc", "trien vong",
    "dinh gia", "khuyen nghi", "nhan dinh", "report", "research", "outlook",
)

# Nhãn dùng chung cho MỌI thẻ báo cáo (ảnh thumbnail, nút "Xem ngay"...) → không phải tiêu đề.
_GENERIC_TITLES = {
    "bao cao", "bao cao phan tich", "bao cao nganh & doanh nghiep", "bao cao nganh va doanh nghiep",
    "bao cao ngay", "bao cao chien luoc & vi mo", "bao cao chien luoc va vi mo",
    "bao cao thi truong chung quyen", "bao cao tong quan", "bao cao doanh nghiep",
    "trung tam phan tich", "xem ngay", "xem chi tiet", "chi tiet", "doc tiep", "tai ve",
    "download", "pdf", "tim hieu ngay", "kham pha ngay", "xem them",
}


def _is_generic_title(title: str) -> bool:
    return ascii_lower(title).strip(" .:-") in _GENERIC_TITLES


def _best_title(anchor) -> str:
    """Chọn tiêu đề tốt nhất trong 1 thẻ <a>: title attr / text / alt ảnh, bỏ nhãn chung."""
    options: list[str] = []
    for value in (anchor.get("title"), anchor.get_text(" ", strip=True)):
        if value and value.strip():
            options.append(re.sub(r"\s+", " ", value.strip()))
    for img in anchor.select("img[alt]"):
        alt = (img.get("alt") or "").strip()
        if alt:
            options.append(re.sub(r"\s+", " ", alt))
    specific = [opt for opt in options if len(opt) >= 10 and not _is_generic_title(opt)]
    if specific:
        return max(specific, key=len)
    return options[0] if options else ""


def _looks_like_report_link(href: str, title: str, row_text: str, scoped: bool) -> bool:
    """Phân biệt LINK BÁO CÁO với link menu/danh mục trên cùng trang danh sách.

    - PDF: cần tiêu đề dạng báo cáo hoặc có ngày.
    - Trang chi tiết (`/chi-tiet/`, `/report/`, `/bao-cao/`...): nhận.
    - Link thường: chỉ nhận khi tiêu đề + ngày đều giống báo cáo (hoặc admin đã
      giới hạn phạm vi bằng link_selector).
    """
    lower_href = (href or "").lower()
    sample = ascii_lower(title)
    reportish = any(key in sample for key in _TITLE_KEYWORDS)
    has_date = bool(parse_date(row_text) or parse_date(title))
    if lower_href.endswith(".pdf"):
        return reportish or has_date
    if any(key in lower_href for key in ("/chi-tiet", "chi_tiet", "/detail", "/report/", "/bao-cao/", "/nghien-cuu/", "baocao")):
        return True
    if reportish and has_date:
        return True
    if scoped and reportish and len((title or "").strip()) >= 20:
        return True
    return scoped and has_date and len((title or "").strip()) >= 20


_PAGINATION_HINTS = (
    "pagination", "pager", "paging", "page-numbers", "page-item", "page-link",
    "page-nav", "pages-nav", "phantrang", "phan-trang", "trang-",
)
_NEXT_LABELS = {
    "next", "next page", "sau", "trang sau", "tiep", "tiep theo", "trang tiep",
    "›", "»", ">", "→", ">>", "sau ›", "trang sau ›",
}
_PAGE_LINK_RE = re.compile(r"(?i)[/?&](?:page|paged|p|trang|pi)\s*[=/]\s*\d+")
_PAGINATION_BLOCK_RE = re.compile(r"(?i)pagination|paging|pager|page-numbers|phantrang|phan-trang|trang-")


def _pagination_context(node) -> str:
    """Class/id của chính node và 3 cấp cha (để nhận diện khối phân trang)."""
    parts: list[str] = []
    current = node
    for _ in range(4):
        if current is None:
            break
        parts.append(" ".join(current.get("class") or []))
        parts.append(str(current.get("id") or ""))
        current = current.parent
    return " ".join(parts).lower()


def _find_next_page(soup, base_url: str) -> str:
    """URL trang danh sách kế tiếp: <link rel="next"> → a[rel=next] → nút Sau/Next/»."""
    for tag in soup.select("link[rel]"):
        rels = {str(value).lower() for value in (tag.get("rel") or [])}
        if "next" in rels:
            href = _absolute(tag.get("href", ""), base_url)
            if href:
                return href

    for anchor in soup.select("a[href]"):
        rels = {str(value).lower() for value in (anchor.get("rel") or [])}
        href = _absolute(anchor.get("href", ""), base_url)
        if not href:
            continue
        if "next" in rels:
            return href
        label = re.sub(r"\s+", " ", ascii_lower(anchor.get_text(" ", strip=True))).strip(" .:-")
        if label not in _NEXT_LABELS and label.strip("›»>→").strip(" .:-") not in _NEXT_LABELS:
            continue
        context = _pagination_context(anchor)
        if _PAGE_LINK_RE.search(href) or any(hint in context for hint in _PAGINATION_HINTS):
            return href
    return ""


def _pagination_numbers(soup) -> list[int]:
    """Các số trang hiển thị trong khối phân trang (hữu ích khi nút trang render bằng JS, không href)."""
    numbers: set[int] = set()
    for block in soup.find_all(class_=_PAGINATION_BLOCK_RE):
        for text in block.find_all(string=True):
            value = text.strip()
            if value.isdigit() and len(value) <= 3:
                numbers.add(int(value))
    return sorted(numbers)


def _parse_html_page(text: str, source: ResearchSource, *, page_url: str = "") -> tuple[list[dict], str, list[int]]:
    """Parse 1 trang danh sách → (ứng viên báo cáo, URL trang kế tiếp, các số trang hiển thị)."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(text or "", "html.parser")
    scope = soup
    if (source.link_selector or "").strip():
        try:
            selected = soup.select_one(source.link_selector.strip())
            if selected is not None:
                scope = selected
        except Exception:  # noqa: BLE001 — selector sai → quét toàn trang
            logger.warning("link_selector không hợp lệ cho nguồn %s", source.code)

    base_url = page_url or source.listing_url or source.website or ""
    seen: dict[str, dict] = {}
    candidates: list[dict] = []
    for anchor in scope.select("a[href]"):
        href = _absolute(anchor.get("href", ""), base_url)
        if not href:
            continue
        title = _best_title(anchor)
        row_text = _row_text(anchor)
        scoped = scope is not soup
        if not title:
            continue
        if _is_generic_title(title) and not (parse_date(title) or parse_date(row_text)):
            # Nhãn chung ("Báo cáo Ngành & Doanh nghiệp") không dùng làm tiêu đề báo cáo.
            continue
        if not _looks_like_report_link(href, title, row_text, scoped):
            continue
        item = _candidate(href, title, source, row_text)
        if not item:
            continue
        previous = seen.get(href)
        # Một báo cáo thường có nhiều thẻ <a> (ảnh, tiêu đề, "Xem ngay") → giữ tiêu đề
        # cụ thể hơn/dài hơn thay vì nhãn chung.
        if previous is not None:
            if len(item["title"]) > len(previous["title"]):
                previous["title"] = item["title"]
            if not previous.get("published_at") and item.get("published_at"):
                previous["published_at"] = item["published_at"]
            continue
        seen[href] = item
        candidates.append(item)
    return candidates, _find_next_page(soup, base_url), _pagination_numbers(soup)


def _parse_rss(text: str, source: ResearchSource) -> list[dict]:
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(text or "", "xml")
    candidates: list[dict] = []
    for node in soup.find_all(["item", "entry"])[:MAX_CANDIDATES]:
        link_tag = node.find("link")
        href = (link_tag.get("href") if link_tag and link_tag.get("href") else (link_tag.get_text(strip=True) if link_tag else ""))
        title = node.find("title").get_text(" ", strip=True) if node.find("title") else ""
        published = node.find("pubDate") or node.find("published") or node.find("updated")
        item = _candidate(_absolute(href, source.listing_url or ""), title, source,
                          published.get_text(" ", strip=True) if published else "")
        if item:
            candidates.append(item)
    return candidates


def _dig(obj, path: str):
    current = obj
    for part in (path or "").split("."):
        if not part:
            continue
        if isinstance(current, dict):
            current = current.get(part)
        elif isinstance(current, list) and part.isdigit():
            current = current[int(part)] if int(part) < len(current) else None
        else:
            return None
        if current is None:
            return None
    return current


def _parse_json(text: str, source: ResearchSource) -> list[dict]:
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise research_pdf.FetchError(f"Nguồn JSON trả dữ liệu không hợp lệ: {exc}") from exc
    cfg = _crawler_config(source)
    items = _dig(payload, cfg.get("item_path") or "") if cfg.get("item_path") else payload
    if isinstance(items, dict):
        items = items.get("items") or items.get("data") or []
    if not isinstance(items, list):
        return []

    title_field = cfg.get("title_field") or "title"
    url_field = cfg.get("url_field") or "url"
    pdf_field = cfg.get("pdf_field") or "pdf_url"
    date_field = cfg.get("date_field") or "published_at"

    candidates: list[dict] = []
    for row in items[:MAX_CANDIDATES]:
        if not isinstance(row, dict):
            continue
        title = str(_dig(row, title_field) or "").strip()
        href = str(_dig(row, url_field) or _dig(row, pdf_field) or "").strip()
        pdf = str(_dig(row, pdf_field) or "").strip()
        item = _candidate(_absolute(href, source.listing_url or ""), title, source, str(_dig(row, date_field) or ""))
        if not item:
            continue
        if pdf:
            item["pdf_url"] = _absolute(pdf, source.listing_url or "")
        candidates.append(item)
    return candidates


# ---------------------------------------------------------------------------
# Ghi báo cáo vào DB
# ---------------------------------------------------------------------------


def add_log(db: Session, *, stage: str, message: str, level: str = "info",
            source_id: int | None = None, report_id: int | None = None,
            job_id: int | None = None, duration_ms: int = 0) -> None:
    db.add(ResearchLog(
        level=level[:10],
        stage=stage[:20],
        message=(message or "")[:4000],
        source_id=source_id,
        report_id=report_id,
        job_id=job_id,
        duration_ms=int(duration_ms or 0),
    ))
    db.commit()


def set_report_symbols(db: Session, report: ResearchReport, symbols: list[str], replace: bool = True) -> None:
    cleaned: list[str] = []
    for sym in symbols or []:
        sym = str(sym or "").strip().upper()
        if sym and sym.isalnum() and len(sym) <= 10 and sym not in cleaned:
            cleaned.append(sym)
    if replace:
        db.query(ResearchReportSymbol).filter(ResearchReportSymbol.report_id == report.id).delete(synchronize_session=False)
    existing = {
        row.symbol
        for row in db.query(ResearchReportSymbol).filter(ResearchReportSymbol.report_id == report.id).all()
    }
    for sym in cleaned:
        if sym not in existing:
            db.add(ResearchReportSymbol(report_id=report.id, symbol=sym))
    db.commit()


def get_report_symbols(db: Session, report_id: int) -> list[str]:
    rows = (
        db.query(ResearchReportSymbol)
        .filter(ResearchReportSymbol.report_id == report_id)
        .order_by(ResearchReportSymbol.symbol)
        .all()
    )
    return [row.symbol for row in rows]


def _blocked_urls(db: Session, source_id: int | None = None) -> set[str]:
    query = db.query(ResearchReportBlocklist.url).filter(ResearchReportBlocklist.url != "")
    if source_id:
        query = query.filter(ResearchReportBlocklist.source_id == source_id)
    return {row[0] for row in query.all()}


def _blocked_hashes(db: Session) -> set[str]:
    return {
        row[0]
        for row in db.query(ResearchReportBlocklist.file_hash)
        .filter(ResearchReportBlocklist.file_hash != "")
        .all()
    }


def ingest_candidates(db: Session, source: ResearchSource, candidates: list[dict], job_id: int | None = None) -> list[ResearchReport]:
    """Thêm báo cáo mới (bỏ qua URL đã có hoặc đã bị xoá vĩnh viễn). Trả về các báo cáo vừa tạo."""
    created: list[ResearchReport] = []
    existing_urls = {
        row[0]
        for row in db.query(ResearchReport.url).filter(ResearchReport.source_id == source.id).all()
    }
    blocked_urls = _blocked_urls(db, source.id)
    for item in candidates:
        url = item.get("url") or ""
        if not url or url in existing_urls or url in blocked_urls:
            continue
        report = ResearchReport(
            source_id=source.id,
            source_name=source.name,
            source_code=source.code,
            title=item.get("title") or "",
            slug=research_slug.build_unique_slug(db, item.get("title") or ""),
            url=url,
            pdf_url=item.get("pdf_url") or "",
            report_type=item.get("report_type") or "company",
            published_at=item.get("published_at"),
            download_status="pending",
            ai_status="pending",
            is_visible=True,
            pdf_allowed=False,
        )
        db.add(report)
        db.flush()
        symbols = research_pdf.extract_symbols(report.title)
        for sym in symbols:
            db.add(ResearchReportSymbol(report_id=report.id, symbol=sym))
        existing_urls.add(url)
        created.append(report)
    source.total_reports = db.query(ResearchReport).filter(
        ResearchReport.source_id == source.id, ResearchReport.deleted_at.is_(None)
    ).count()
    db.commit()
    if created:
        add_log(db, stage="crawl", level="info",
                message=f"{source.name}: phát hiện {len(created)} báo cáo mới",
                source_id=source.id, job_id=job_id)
    return created


def _merge_duplicate(db: Session, report: ResearchReport, duplicate_of: ResearchReport, job_id: int | None) -> None:
    """Báo cáo trùng nội dung (cùng file hash) → gộp mã cổ phiếu rồi bỏ bản trùng."""
    symbols = {row.symbol for row in db.query(ResearchReportSymbol).filter(ResearchReportSymbol.report_id == report.id).all()}
    symbols |= set(get_report_symbols(db, duplicate_of.id))
    set_report_symbols(db, duplicate_of, sorted(symbols))
    add_log(db, stage="parse", level="info",
            message=f"Bỏ báo cáo trùng nội dung: {report.title} (trùng #{duplicate_of.id})",
            source_id=report.source_id, report_id=duplicate_of.id, job_id=job_id)
    db.delete(report)
    db.commit()


def _discard_blocked_report(db: Session, report: ResearchReport, job_id: int | None) -> None:
    """Báo cáo trùng nội dung đã bị xoá vĩnh viễn trước đó → bỏ (không lưu lại)."""
    add_log(db, stage="crawl", level="info",
            message=f"Bỏ báo cáo đã bị xoá vĩnh viễn trước đó: {report.title}",
            source_id=report.source_id, report_id=report.id, job_id=job_id)
    db.query(ResearchReportSymbol).filter(ResearchReportSymbol.report_id == report.id).delete(synchronize_session=False)
    db.delete(report)
    db.commit()


def find_pdf_link(html: str, base_url: str) -> str:
    """Tìm link PDF trong trang chi tiết báo cáo (ưu tiên thẻ <a>, fallback regex)."""
    from bs4 import BeautifulSoup

    soup = BeautifulSoup(html or "", "html.parser")
    for anchor in soup.select("a[href]"):
        href = _absolute(anchor.get("href", ""), base_url)
        if href and urlparse(href).path.lower().endswith(".pdf"):
            return href
    match = re.search(r"https?://[^\"'\s<>]+\.pdf[^\"'\s<>]*", html or "", re.IGNORECASE)
    return match.group(0) if match else ""


def process_report(db: Session, report: ResearchReport, job_id: int | None = None) -> bool:
    """Tải & trích xuất nội dung 1 báo cáo. Trả True nếu có nội dung dùng được."""
    started = time.perf_counter()
    try:
        text = ""
        pages = 0
        engine = ""
        ocr_used = False
        source = db.query(ResearchSource).filter(ResearchSource.id == report.source_id).first()

        target = (report.pdf_url or "").strip()
        if not target and urlparse(report.url or "").path.lower().endswith(".pdf"):
            target = report.url

        if target:
            data = research_pdf.fetch_bytes(target)
            digest = research_pdf.sha256_hex(data)
            if digest in _blocked_hashes(db):
                _discard_blocked_report(db, report, job_id)
                return False
            duplicate = (
                db.query(ResearchReport)
                .filter(ResearchReport.file_hash == digest, ResearchReport.id != report.id,
                        ResearchReport.deleted_at.is_(None))
                .first()
            )
            if duplicate is not None:
                _merge_duplicate(db, report, duplicate, job_id)
                return bool(duplicate.content_text)
            report.file_hash = digest
            db.commit()
            text, pages, engine, ocr_used = research_pdf.extract_pdf_text(data)
            add_log(db, stage="download", message=f"Đã tải PDF ({max(1, len(data) // 1024)}KB): {report.title}",
                    source_id=report.source_id, report_id=report.id, job_id=job_id)
        elif report.url:
            raw = research_pdf.fetch_bytes(report.url)
            if raw[:4] == b"%PDF":
                digest = research_pdf.sha256_hex(raw)
                if digest in _blocked_hashes(db):
                    _discard_blocked_report(db, report, job_id)
                    return False
                report.file_hash = digest
                db.commit()
                text, pages, engine, ocr_used = research_pdf.extract_pdf_text(raw)
            else:
                html = _decode(raw)
                embedded_pdf = find_pdf_link(html, report.url)
                if embedded_pdf:
                    # Trang chi tiết thường chỉ có tóm tắt → tải PDF gốc để phân tích đầy đủ.
                    report.pdf_url = embedded_pdf
                    db.commit()
                    data = research_pdf.fetch_bytes(embedded_pdf)
                    digest = research_pdf.sha256_hex(data)
                    if digest in _blocked_hashes(db):
                        _discard_blocked_report(db, report, job_id)
                        return False
                    duplicate = (
                        db.query(ResearchReport)
                        .filter(ResearchReport.file_hash == digest, ResearchReport.id != report.id,
                                ResearchReport.deleted_at.is_(None))
                        .first()
                    )
                    if duplicate is not None:
                        _merge_duplicate(db, report, duplicate, job_id)
                        return bool(duplicate.content_text)
                    report.file_hash = digest
                    db.commit()
                    text, pages, engine, ocr_used = research_pdf.extract_pdf_text(data)
                    add_log(db, stage="download", message=f"Đã tải PDF gốc ({max(1, len(data) // 1024)}KB): {report.title}",
                            source_id=report.source_id, report_id=report.id, job_id=job_id)
                else:
                    text = research_pdf.extract_html_text(html, report.title)
                    engine = "html"
                if report.published_at is None:
                    report.published_at = parse_date(html)
            add_log(db, stage="download", message=f"Đã tải trang báo cáo: {report.title}",
                    source_id=report.source_id, report_id=report.id, job_id=job_id)
        else:
            raise research_pdf.FetchError("Báo cáo không có URL nội dung/PDF")

        if len(text.strip()) < 80:
            raise research_pdf.FetchError("Không trích xuất được nội dung (PDF có thể là ảnh scan không có OCR)")

        report.content_text = text
        report.content_chars = len(text)
        report.page_count = pages
        report.parse_engine = engine
        report.ocr_used = ocr_used
        report.download_status = "done"
        report.last_error = ""
        if not report.recommendation:
            report.recommendation = research_pdf.guess_recommendation(text)
        if report.target_price is None:
            report.target_price = research_pdf.guess_target_price(text)
        if not get_report_symbols(db, report.id):
            set_report_symbols(db, report, research_pdf.extract_symbols(report.title, text))
        if report.published_at is None:
            report.published_at = parse_date(report.title)
        if report.target_price and report.price_at_report:
            report.upside_pct = round((report.target_price / report.price_at_report - 1) * 100, 2)
        db.commit()
        if engine == "tesseract-ocr":
            add_log(db, stage="ocr", message=f"Đã OCR báo cáo: {report.title}",
                    source_id=report.source_id, report_id=report.id, job_id=job_id)
        add_log(db, stage="parse", message=f"Trích xuất {len(text):,} ký tự / {pages} trang: {report.title}".replace(",", "."),
                source_id=report.source_id, report_id=report.id, job_id=job_id,
                duration_ms=int((time.perf_counter() - started) * 1000))
        return True
    except Exception as exc:  # noqa: BLE001 — lỗi 1 báo cáo không làm hỏng cả job
        db.rollback()
        report = db.query(ResearchReport).filter(ResearchReport.id == report.id).first()
        if report is not None and report.download_status != "done":
            report.download_status = "error"
            report.last_error = str(exc)[:2000]
            db.commit()
        add_log(db, stage="parse", level="error",
                message=f"Lỗi xử lý báo cáo #{getattr(report, 'id', '?')}: {exc}",
                source_id=getattr(report, "source_id", None), report_id=getattr(report, "id", None),
                job_id=job_id, duration_ms=int((time.perf_counter() - started) * 1000))
        return False
