/* VinaFintech — Trang "Báo cáo phân tích" (danh sách báo cáo từ công ty chứng khoán)
   Dữ liệu: /api/research/* (chỉ báo cáo đã được quản trị duyệt nội dung AI — không dùng dữ liệu demo). */
(function () {
    'use strict';

    var API = '/api/research';
    var PAGE_SIZE = 12;
    var state = {
        source: '',
        type: '',
        time: '',
        symbols: [],
        dateFrom: '',
        dateTo: '',
        sort: 'newest',
        page: 1,
        pages: 1,
        total: 0,
        loading: false
    };

    function $(id) { return document.getElementById(id); }
    function esc(s) {
        return String(s == null ? '' : s).replace(/[&<>"']/g, function (c) {
            return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
        });
    }
    function fmtDate(value) {
        if (!value) return '—';
        var parts = String(value).slice(0, 10).split('-');
        if (parts.length !== 3) return esc(value);
        return parts[2] + '/' + parts[1] + '/' + parts[0];
    }
    function fmtNumber(n) {
        var v = Number(n);
        if (!isFinite(v) || v === 0) return '—';
        return v.toLocaleString('vi-VN', { maximumFractionDigits: 2 });
    }
    function fmtPrice(n) {
        var v = Number(n);
        if (!isFinite(v) || v <= 0) return '';
        return v.toLocaleString('vi-VN', { maximumFractionDigits: 2 }) + ' đ';
    }
    function todayISO(offsetDays) {
        var d = new Date();
        if (offsetDays) d.setDate(d.getDate() - offsetDays);
        var mm = String(d.getMonth() + 1).padStart(2, '0');
        var dd = String(d.getDate()).padStart(2, '0');
        return d.getFullYear() + '-' + mm + '-' + dd;
    }

    function apiGet(path) {
        return fetch(API + path, { headers: { Accept: 'application/json' } }).then(function (res) {
            if (!res.ok) throw new Error('HTTP ' + res.status);
            return res.json();
        });
    }

    // ------------------------------------------------------------------
    // Metadata: thống kê + nguồn + loại báo cáo
    // ------------------------------------------------------------------
    function loadMeta() {
        apiGet('/stats').then(function (stats) {
            if (stats.latest_update) {
                var d = new Date(stats.latest_update);
                var pill = $('rcUpdatedAt');
                if (pill) {
                    pill.style.display = 'inline-block';
                    pill.innerHTML = '<i class="far fa-clock"></i> Cập nhật lần cuối: <b>'
                        + d.toLocaleString('vi-VN', { hour12: false }) + '</b>';
                }
            }
        }).catch(function () { /* không chặn danh sách nếu stats lỗi */ });

        apiGet('/sources').then(function (rows) {
            var select = $('rcSource');
            rows.filter(function (row) { return row.enabled || row.total_reports > 0; }).forEach(function (row) {
                var option = document.createElement('option');
                option.value = String(row.id);
                option.textContent = (row.short_name || row.name) + (row.total_reports ? ' (' + row.total_reports + ')' : '');
                select.appendChild(option);
            });
        }).catch(function () {});

        apiGet('/types').then(function (rows) {
            var select = $('rcType');
            rows.forEach(function (row) {
                var option = document.createElement('option');
                option.value = row.key;
                option.textContent = row.label;
                select.appendChild(option);
            });
        }).catch(function () {});
    }

    // ------------------------------------------------------------------
    // Query
    // ------------------------------------------------------------------
    function buildQuery() {
        var params = new URLSearchParams();
        if (state.source) params.set('source', state.source);
        if (state.type) params.set('type', state.type);
        if (state.symbols.length) params.set('symbols', state.symbols.join(','));
        if (state.dateFrom) params.set('date_from', state.dateFrom);
        if (state.dateTo) params.set('date_to', state.dateTo);
        if (state.sort) params.set('sort', state.sort);
        params.set('page', String(state.page));
        params.set('page_size', String(PAGE_SIZE));
        return params.toString();
    }

    function applyTimeRange() {
        if (state.time === 'custom') {
            $('rcDateRow').style.display = 'grid';
            state.dateFrom = $('rcDateFrom').value || '';
            state.dateTo = $('rcDateTo').value || '';
            return;
        }
        $('rcDateRow').style.display = 'none';
        state.dateFrom = '';
        state.dateTo = '';
        if (state.time === 'today') state.dateFrom = todayISO(0);
        else if (state.time) state.dateFrom = todayISO(parseInt(state.time, 10));
    }

    function loadReports() {
        if (state.loading) return;
        state.loading = true;
        renderLoading();
        apiGet('/reports?' + buildQuery()).then(function (data) {
            state.pages = data.pages || 1;
            state.total = data.total || 0;
            renderReports(data.items || []);
            renderPager();
        }).catch(function (err) {
            renderError(err);
        }).finally(function () {
            state.loading = false;
        });
    }

    // ------------------------------------------------------------------
    // Render
    // ------------------------------------------------------------------
    function renderLoading() {
        $('rcResultInfo').textContent = 'Đang tải báo cáo…';
        $('rcList').innerHTML = '<div class="rc-skeleton"><div class="sk"></div><div class="sk"></div><div class="sk"></div></div>';
        $('rcPager').innerHTML = '';
    }

    // Danh sách công khai chỉ gồm báo cáo đã được duyệt nội dung AI.
    function aiBadge() {
        return '<span class="rc-badge ai-done"><i class="fas fa-circle-check"></i> AI đã phân tích</span>';
    }

    // Màu badge khuyến nghị: Mua mạnh (xanh đậm) · Mua/Khả quan (xanh) ·
    // Nắm giữ/Trung lập (vàng) · Bán/Kém khả quan (đỏ) · Không khuyến nghị (xám).
    // Thứ tự kiểm tra quan trọng: "MUA MẠNH" trước "MUA", "KÉM KHẢ QUAN" trước "KHẢ QUAN".
    var REC_RULES = [
        { cls: 'rec-strong', keys: ['MUA MẠNH', 'MUA MANH', 'TÍCH CỰC', 'TICH CUC', 'STRONG BUY', 'OUTPERFORM'] },
        { cls: 'rec-sell', keys: ['KÉM KHẢ QUAN', 'KEM KHA QUAN', 'GIẢM TỶ TRỌNG', 'GIAM TY TRONG', 'BÁN', 'BAN', 'SELL', 'UNDERPERFORM'] },
        { cls: 'rec-none', keys: ['KHÔNG KHUYẾN NGHỊ', 'KHONG KHUYEN NGHI', 'KHÁC', 'KHAC'] },
        { cls: 'rec-hold', keys: ['NẮM GIỮ', 'NAM GIU', 'TRUNG LẬP', 'TRUNG LAP', 'HOLD', 'NEUTRAL', 'THEO DÕI', 'THEO DOI'] },
        { cls: 'rec-buy', keys: ['MUA', 'KHẢ QUAN', 'KHA QUAN', 'BUY', 'ACCUMULATE', 'TĂNG TỶ TRỌNG', 'TANG TY TRONG'] }
    ];

    function recClass(text) {
        var sample = ' ' + String(text || '').toUpperCase() + ' ';
        for (var i = 0; i < REC_RULES.length; i += 1) {
            for (var j = 0; j < REC_RULES[i].keys.length; j += 1) {
                if (sample.indexOf(REC_RULES[i].keys[j]) !== -1) return REC_RULES[i].cls;
            }
        }
        return 'rec-none';
    }

    function symbolBadges(item) {
        var list = [];
        (item.symbols || []).forEach(function (sym) {
            var value = String(sym || '').trim().toUpperCase();
            if (value && list.indexOf(value) === -1) list.push(value);
        });
        if (!list.length) return '';
        var html = '<span class="rc-sym-badge">' + esc(list[0]) + '</span>';
        if (list.length > 1) {
            html += '<span class="rc-sym-more" title="' + esc(list.join(', ')) + '">+' + (list.length - 1) + '</span>';
        }
        return html;
    }

    // Nút tải chỉ hoạt động khi báo cáo được cấp quyền phân phối PDF (pdf_allowed).
    function downloadControl(item) {
        var url = String(item.pdf_url || '').trim();
        if (item.pdf_allowed && url) {
            return '<a class="rc-dl" data-download href="' + esc(url) + '" target="_blank" rel="noopener noreferrer" download>'
                + '<i class="fas fa-download"></i> Tải PDF</a>';
        }
        return '<span class="rc-dl is-disabled" title="Chưa được cấp quyền phân phối PDF của báo cáo này">'
            + '<i class="fas fa-lock"></i> Tải PDF</span>';
    }

    function cardHtml(item) {
        var rec = String(item.recommendation || item.ai_recommendation || '').trim();
        var recHtml = rec ? '<span class="rc-rec ' + recClass(rec) + '">' + esc(rec) + '</span>' : '';
        var dateHtml = item.published_at
            ? '<span class="rc-date"><i class="far fa-calendar"></i> ' + fmtDate(item.published_at) + '</span>'
            : '';
        var meta = [];
        if (item.analyst) meta.push('<span><i class="fas fa-user-tie"></i> ' + esc(item.analyst) + '</span>');
        var target = fmtPrice(item.target_price);
        if (target) meta.push('<span>Giá mục tiêu <b>' + esc(target) + '</b></span>');
        if (item.upside_pct != null && isFinite(item.upside_pct)) {
            var upside = Number(item.upside_pct);
            meta.push('<span>Upside <b class="' + (upside >= 0 ? 'up' : 'down') + '">'
                + (upside >= 0 ? '+' : '') + upside.toFixed(1) + '%</b></span>');
        }
        var summary = item.ai_summary_short
            ? '<div class="rc-ai-summary">' + esc(item.ai_summary_short) + '</div>'
            : '';
        var key = String(item.slug || item.id);
        return ''
            + '<article class="rc-card" data-id="' + item.id + '" data-slug="' + esc(key) + '">'
            + '  <div class="rc-card-top">'
            + '    <div class="rc-card-syms">' + symbolBadges(item) + '</div>'
            + '    <div class="rc-card-rec">' + recHtml + dateHtml + '</div>'
            + '  </div>'
            + '  <a class="rc-card-title" href="/BaoCaoPhanTich/' + encodeURIComponent(key) + '" data-slug="' + esc(key) + '">'
            + '    <h3>' + esc(item.title) + '</h3>'
            + '  </a>'
            + '  <div class="rc-source">'
            + '    <span class="badge-src">' + esc(item.source_name) + '</span>'
            + '    <span class="rc-badge type">' + esc(item.report_type_label) + '</span>'
            + '  </div>'
            + (meta.length ? '  <div class="rc-card-meta">' + meta.join('') + '</div>' : '')
            + summary
            + '  <div class="rc-card-foot">' + aiBadge() + downloadControl(item) + '</div>'
            + '</article>';
    }

    function renderReports(items) {
        var info = $('rcResultInfo');
        if (!items.length) {
            info.innerHTML = 'Không có báo cáo phù hợp.';
            $('rcList').innerHTML = ''
                + '<div class="rc-empty">'
                + '<i class="fas fa-folder-open"></i>'
                + '<h3>Chưa có báo cáo phân tích</h3>'
                + '<div>Hệ thống đang thu thập báo cáo từ các công ty chứng khoán. '
                + 'Hãy thử xóa bộ lọc hoặc quay lại sau.</div>'
                + '</div>';
            return;
        }
        info.innerHTML = 'Hiển thị <b>' + items.length + '</b> / <b>' + fmtNumber(state.total) + '</b> báo cáo';
        $('rcList').innerHTML = items.map(cardHtml).join('');
        // Nội dung tóm tắt AI (đã duyệt) đã có sẵn trong danh sách — không gọi thêm request.
    }

    function renderPager() {
        var pager = $('rcPager');
        if (state.pages <= 1) { pager.innerHTML = ''; return; }
        var html = '';
        html += '<button type="button" data-page="' + (state.page - 1) + '" ' + (state.page <= 1 ? 'disabled' : '') + '>'
            + '<i class="fas fa-chevron-left"></i></button>';
        var start = Math.max(1, state.page - 2);
        var end = Math.min(state.pages, start + 4);
        start = Math.max(1, end - 4);
        for (var page = start; page <= end; page += 1) {
            html += '<button type="button" data-page="' + page + '" class="' + (page === state.page ? 'active' : '') + '">' + page + '</button>';
        }
        html += '<button type="button" data-page="' + (state.page + 1) + '" ' + (state.page >= state.pages ? 'disabled' : '') + '>'
            + '<i class="fas fa-chevron-right"></i></button>';
        html += '<span class="info">Trang ' + state.page + ' / ' + state.pages + '</span>';
        pager.innerHTML = html;
    }

    function renderError(err) {
        $('rcResultInfo').textContent = 'Không tải được danh sách báo cáo.';
        $('rcList').innerHTML = ''
            + '<div class="rc-error">'
            + '<i class="fas fa-triangle-exclamation"></i>'
            + '<h3>Đã xảy ra lỗi</h3>'
            + '<div>Không thể tải dữ liệu báo cáo (' + esc(err && err.message ? err.message : 'lỗi mạng') + ').</div>'
            + '<button type="button" class="rc-btn primary" style="margin-top:12px;" id="rcRetryBtn">'
            + '<i class="fas fa-rotate-right"></i> Thử lại</button>'
            + '</div>';
        var retry = $('rcRetryBtn');
        if (retry) retry.addEventListener('click', loadReports);
    }

    // ------------------------------------------------------------------
    // Symbol autocomplete + chips
    // ------------------------------------------------------------------
    var acTimer = null;
    function bindSymbolInput() {
        var input = $('rcSymbolInput');
        var ac = $('rcSymbolAc');
        input.addEventListener('input', function () {
            var value = input.value.trim();
            clearTimeout(acTimer);
            if (!value) { ac.classList.remove('show'); ac.innerHTML = ''; return; }
            acTimer = setTimeout(function () {
                apiGet('/symbols?q=' + encodeURIComponent(value) + '&limit=10').then(function (rows) {
                    rows = rows.filter(function (row) { return state.symbols.indexOf(row.symbol) === -1; });
                    if (!rows.length) { ac.classList.remove('show'); ac.innerHTML = ''; return; }
                    ac.innerHTML = rows.map(function (row) {
                        return '<button type="button" data-sym="' + esc(row.symbol) + '">'
                            + '<span>' + esc(row.symbol) + '</span><span class="count">' + row.count + ' báo cáo</span></button>';
                    }).join('');
                    ac.classList.add('show');
                }).catch(function () { ac.classList.remove('show'); });
            }, 180);
        });
        input.addEventListener('keydown', function (event) {
            if (event.key === 'Enter') {
                event.preventDefault();
                var value = input.value.trim().toUpperCase();
                if (/^[A-Z0-9.]{2,10}$/.test(value)) addSymbol(value);
            }
            if (event.key === 'Escape') ac.classList.remove('show');
        });
        ac.addEventListener('click', function (event) {
            var btn = event.target.closest('button[data-sym]');
            if (!btn) return;
            addSymbol(btn.getAttribute('data-sym'));
        });
        document.addEventListener('click', function (event) {
            if (!ac.contains(event.target) && event.target !== input) ac.classList.remove('show');
        });
    }

    function addSymbol(symbol) {
        symbol = String(symbol || '').trim().toUpperCase();
        if (!symbol || state.symbols.indexOf(symbol) !== -1) return;
        state.symbols.push(symbol);
        $('rcSymbolInput').value = '';
        $('rcSymbolAc').classList.remove('show');
        renderSymbolChips();
        state.page = 1;
        loadReports();
    }

    function renderSymbolChips() {
        var box = $('rcSymbolPicked');
        box.innerHTML = state.symbols.map(function (sym) {
            return '<span class="rc-chip">' + esc(sym) + '<button type="button" data-remove="' + esc(sym) + '" aria-label="Bỏ ' + esc(sym) + '">✕</button></span>';
        }).join('');
    }

    function bindSymbolChips() {
        $('rcSymbolPicked').addEventListener('click', function (event) {
            var btn = event.target.closest('button[data-remove]');
            if (!btn) return;
            state.symbols = state.symbols.filter(function (sym) { return sym !== btn.getAttribute('data-remove'); });
            renderSymbolChips();
            state.page = 1;
            loadReports();
        });
    }

    // ------------------------------------------------------------------
    // Events
    // ------------------------------------------------------------------
    function submitFilter() {
        state.source = $('rcSource').value;
        state.type = $('rcType').value;
        state.sort = $('rcSort').value;
        state.time = $('rcTime').value;
        applyTimeRange();
        state.page = 1;
        loadReports();
    }

    function resetFilters() {
        state = Object.assign(state, {
            source: '', type: '', time: '', symbols: [], dateFrom: '', dateTo: '', sort: 'newest', page: 1
        });
        $('rcSource').value = '';
        $('rcType').value = '';
        $('rcTime').value = '';
        $('rcSort').value = 'newest';
        $('rcDateFrom').value = '';
        $('rcDateTo').value = '';
        $('rcDateRow').style.display = 'none';
        renderSymbolChips();
        loadReports();
    }

    function openDetail(key) {
        // Trang nằm trong iframe của shell → nhờ shell đổi URL/nội dung (không lồng shell vào iframe).
        const slug = String(key || '').trim();
        if (!slug) return;
        const host = (window.top && window.top !== window) ? window.top : null;
        if (host) {
            host.postMessage({ type: 'vinafintech-open-baocao', slug: slug }, '*');
            return;
        }
        window.location.href = '/BaoCaoPhanTich/' + encodeURIComponent(slug);
    }

    function bindEvents() {
        $('rcResetBtn').addEventListener('click', resetFilters);
        $('rcSource').addEventListener('change', submitFilter);
        $('rcType').addEventListener('change', submitFilter);
        $('rcSort').addEventListener('change', submitFilter);
        $('rcTime').addEventListener('change', submitFilter);
        $('rcDateFrom').addEventListener('change', submitFilter);
        $('rcDateTo').addEventListener('change', submitFilter);
        $('rcList').addEventListener('click', function (event) {
            // Nút tải PDF tự mở file (chỉ khi được phép phân phối) — không mở trang chi tiết.
            if (event.target.closest('.rc-dl')) return;
            var title = event.target.closest('a.rc-card-title');
            if (title) {
                event.preventDefault();
                openDetail(title.getAttribute('data-slug'));
                return;
            }
            // Bấm vào phần còn lại của card cũng mở trang chi tiết.
            var card = event.target.closest('.rc-card');
            if (card) openDetail(card.getAttribute('data-slug'));
        });
        $('rcPager').addEventListener('click', function (event) {
            var btn = event.target.closest('button[data-page]');
            if (!btn || btn.disabled) return;
            var page = parseInt(btn.getAttribute('data-page'), 10);
            if (!page || page < 1 || page > state.pages || page === state.page) return;
            state.page = page;
            loadReports();
            window.scrollTo({ top: 0, behavior: 'smooth' });
        });
        bindSymbolInput();
        bindSymbolChips();
    }

    // Đọc bộ lọc từ URL (?symbol=...) để deep-link từ trang cổ phiếu.
    function initFromUrl() {
        try {
            var params = new URLSearchParams(window.location.search);
            var symbol = (params.get('ticker') || params.get('symbol') || '').toUpperCase();
            if (symbol) state.symbols = [symbol];
        } catch (e) {}
    }

    document.addEventListener('DOMContentLoaded', function () {
        initFromUrl();
        bindEvents();
        renderSymbolChips();
        loadMeta();
        loadReports();
        window.openResearchReport = openDetail;
    });
})();
